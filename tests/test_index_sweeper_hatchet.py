"""Hatchet 原生定时清扫任务（#296）离线单元测试。

覆盖：
1. ``index_sweeper_task`` 绑定 Hatchet 原生 ``on_crons`` 表达式（无重试），并注册在
   ``hatchet_app.TASK_SPECS``；
2. 进程内守护线程管理逻辑（``start_sweeper_thread`` / ``stop_sweeper_thread`` /
   ``_sweeper_loop`` / ``run_in_worker_loop``）彻底移除；
3. ``index_sweeper_task`` 入口经 Redis 单实例锁（``SWEEP_LOCK_KEY``）节流并在抢到锁后
   原生异步调用 ``sweep_once``；
4. 四项清扫动作（代落后重投、租约过期恢复/放弃、用量日汇总、保留期清理）全部幂等，
   且重投经真实 ``enqueue_document`` 缝以 ``DispatchPriority.LOW`` 派发（无 ``queue``）。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import hatchet_app
from app.services import generation_sweep
from app.services.index_dispatch import DispatchPriority
from app.services.retention import (
    GenerationRetentionOutcome,
    UsageRetentionOutcome,
    VersionRetentionOutcome,
)
from app.tasks import index_sweeper


class _MemoryRedisLock:
    """支持多把不同 key 的 ``SET key val NX EX ttl`` 内存替身。"""

    def __init__(self, *, held_keys: set[str] | None = None, explode: bool = False) -> None:
        self.held: set[str] = set(held_keys or ())
        self.explode = explode
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def set(self, key: str, value: str, **kwargs: Any) -> bool | None:
        self.calls.append((key, kwargs))
        if self.explode:
            raise RuntimeError("redis down")
        if key in self.held:
            return None
        self.held.add(key)
        return True


def _patch_redis(monkeypatch: pytest.MonkeyPatch, lock: _MemoryRedisLock) -> None:
    class _Client:
        @staticmethod
        def get_redis_client() -> _MemoryRedisLock:
            return lock

    monkeypatch.setattr(index_sweeper, "redis_client", _Client())


def test_index_sweeper_task_has_native_hatchet_cron_and_no_daemon_thread_logic() -> None:
    assert ("app.tasks.index_sweeper", "index_sweeper_task") in hatchet_app.TASK_SPECS
    collected = hatchet_app.collect_workflows([("app.tasks.index_sweeper", "index_sweeper_task")])
    assert collected == [index_sweeper.index_sweeper_task]
    assert index_sweeper.index_sweeper_task.name == "index-sweeper"
    assert index_sweeper.index_sweeper_task._config.on_crons == ["* * * * *"]
    assert index_sweeper.index_sweeper_task._task._retries == 0
    assert index_sweeper.index_sweeper_task._task._execution_timeout >= timedelta(minutes=5)

    for removed in (
        "start_sweeper_thread",
        "stop_sweeper_thread",
        "_sweeper_loop",
        "_sweeper_thread",
        "_sweeper_stop",
        "_try_lock_in_the_worker_loop",
    ):
        assert not hasattr(index_sweeper, removed), f"旧守护线程符号不应残留: {removed}"

    source = Path(index_sweeper.__file__).read_text(encoding="utf-8")
    assert "run_in_worker_loop" not in source
    assert "threading.Thread" not in source
    assert "REBUILD_QUEUE" not in source


@pytest.mark.asyncio
async def test_index_sweeper_task_acquires_sweep_lock_and_skips_when_held_or_redis_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sweep_calls = 0

    async def _fake_sweep_once() -> dict[str, int]:
        nonlocal sweep_calls
        sweep_calls += 1
        return {
            "stale_redispatched": 1,
            "revived": 2,
            "rolled": 2,
            "events_deleted": 10,
            "daily_deleted": 0,
            "versions_purged": 1,
            "generation_chunks_purged": 5,
        }

    monkeypatch.setattr(index_sweeper, "sweep_once", _fake_sweep_once)

    # 1) 抢到锁 -> 执行 sweep_once
    lock = _MemoryRedisLock()
    _patch_redis(monkeypatch, lock)
    first = await index_sweeper.index_sweeper_task.aio_mock_run()
    assert sweep_calls == 1
    assert first["stale_redispatched"] == 1
    assert first["revived"] == 2
    assert lock.calls[0][0] == index_sweeper.SWEEP_LOCK_KEY
    assert lock.calls[0][1] == {"nx": True, "ex": index_sweeper.SWEEP_LOCK_TTL_SECONDS}

    # 2) 锁已被占用 -> 跳过不重复执行
    second = await index_sweeper.index_sweeper_task.aio_mock_run()
    assert sweep_calls == 1
    assert second == {"skipped": 1}

    # 3) Redis 异常 -> 降级跳过不抛异常
    _patch_redis(monkeypatch, _MemoryRedisLock(explode=True))
    third = await index_sweeper.index_sweeper_task.aio_mock_run()
    assert sweep_calls == 1
    assert third == {"skipped": 1}


@pytest.mark.asyncio
async def test_sweep_once_executes_all_four_actions_idempotently_with_low_priority_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    _offline_dispatch: Any,
) -> None:
    """验证全部 4 项清扫动作走真实异步投递缝，重投均为 LOW 优先级，第二轮节流幂等。"""

    lock = _MemoryRedisLock()
    _patch_redis(monkeypatch, lock)

    @asynccontextmanager
    async def _fake_session():
        yield SimpleNamespace(info={})

    @asynccontextmanager
    async def _noop_tx(_db: Any):
        yield

    stale_doc = SimpleNamespace(
        id="doc-expired",
        tenant_id="tenant-a",
        kb_id="kb-1",
        current_version=2,
        pending_version=3,
        redispatch_count=1,
    )
    give_up_doc = SimpleNamespace(
        id="doc-give-up",
        tenant_id="tenant-a",
        kb_id="kb-1",
        current_version=1,
        pending_version=None,
        redispatch_count=index_sweeper.MAX_LEASE_REDISPATCH,
    )
    claims_state = [stale_doc, give_up_doc]
    marked_failed: list[str] = []
    cleared: list[str] = []

    async def _stale_gen(_db: Any) -> list[generation_sweep.StaleDocumentDispatch]:
        return [
            generation_sweep.StaleDocumentDispatch(
                document_id="doc-lagging",
                tenant_id="tenant-b",
                kb_id="kb-2",
                doc_version=5,
            )
        ]

    async def _list_stale_claims(_db: Any, *, claimed_before: Any) -> list[Any]:
        return list(claims_state)

    async def _clear_claim(_db: Any, document_id: str, *, tenant_id: str) -> None:
        cleared.append(document_id)
        claims_state[:] = [d for d in claims_state if d.id != document_id]

    async def _mark_failed(_db: Any, document_id: str, *, tenant_id: str) -> None:
        marked_failed.append(document_id)
        claims_state[:] = [d for d in claims_state if d.id != document_id]

    async def _noop_commit(_db: Any) -> None:
        return None

    async def _no_gaps(_db: Any, *, days: int, today: date | None = None) -> list[date]:
        return []

    async def _rollup_day(_db: Any, _day: date) -> list[dict[str, Any]]:
        return []

    async def _purge_versions(_db: Any, **_kw: Any) -> VersionRetentionOutcome:
        return VersionRetentionOutcome(documents=1, purged_versions=2, failed_documents=0)

    async def _purge_generations(_db: Any) -> GenerationRetentionOutcome:
        return GenerationRetentionOutcome(documents=1, purged_chunks=8)

    async def _purge_usage(_db: Any, **_kw: Any) -> UsageRetentionOutcome:
        return UsageRetentionOutcome(events_deleted=15, daily_deleted=3, skipped_days=[])

    clock = [2000.0]
    monkeypatch.setattr(index_sweeper.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(index_sweeper, "_last_generation_sweep_at", None)
    monkeypatch.setattr(index_sweeper.generation_sweep, "redispatch_stale_documents", _stale_gen)
    monkeypatch.setattr(index_sweeper.document_repository, "list_stale_claims", _list_stale_claims)
    monkeypatch.setattr(index_sweeper.document_repository, "clear_stale_claim", _clear_claim)
    monkeypatch.setattr(index_sweeper.document_repository, "mark_stale_as_failed", _mark_failed)
    monkeypatch.setattr(index_sweeper, "async_commit_now", _noop_commit)
    monkeypatch.setattr(index_sweeper, "async_transaction", _noop_tx)
    monkeypatch.setattr(index_sweeper, "days_missing_rollup", _no_gaps)
    monkeypatch.setattr(index_sweeper, "rollup_day", _rollup_day)
    monkeypatch.setattr(index_sweeper.retention, "purge_versions", _purge_versions)
    monkeypatch.setattr(index_sweeper.retention, "purge_generations", _purge_generations)
    monkeypatch.setattr(index_sweeper.retention, "purge_usage", _purge_usage)

    async def _reconcile_ok(_db: Any) -> Any:
        return SimpleNamespace(
            documents=2,
            chunks=5,
            disagreements=0,
            has_disagreements=False,
            keyword_state="checked",
        )

    monkeypatch.setattr(
        index_sweeper.document_version_reconcile,
        "reconcile_document_versions",
        _reconcile_ok,
    )

    stats1 = await index_sweeper.sweep_once(session_factory=lambda: _fake_session)

    assert stats1 == {
        "stale_redispatched": 1,
        "revived": 1,
        "rolled": 2,
        "events_deleted": 15,
        "daily_deleted": 3,
        "versions_purged": 2,
        "generation_chunks_purged": 8,
        "reconcile_disagreements": 0,
    }
    assert cleared == ["doc-expired"]
    assert marked_failed == ["doc-give-up"]
    assert index_sweeper.ROLLUP_LOCK_KEY in lock.held
    assert index_sweeper.RETENTION_LOCK_KEY in lock.held
    assert index_sweeper.VERIFY_LOCK_KEY in lock.held

    # 验证通过真实 enqueue_document 缝到达 _offline_dispatch.index 的载荷与 LOW 优先级
    assert len(_offline_dispatch.index.calls) == 2
    first_call, second_call = _offline_dispatch.index.calls
    assert first_call["priority"] is DispatchPriority.LOW
    assert first_call["payload"] == {
        "document_id": "doc-lagging",
        "tenant_id": "tenant-b",
        "kb_id": "kb-2",
        "request_id": None,
        "reparse": False,
        "doc_version": 5,
        "allow_success": False,
    }
    assert "queue" not in first_call["payload"]

    assert second_call["priority"] is DispatchPriority.LOW
    assert second_call["payload"] == {
        "document_id": "doc-expired",
        "tenant_id": "tenant-a",
        "kb_id": "kb-1",
        "request_id": None,
        "reparse": False,
        "doc_version": 3,
        "allow_success": False,
    }
    assert "queue" not in second_call["payload"]

    # 第二轮立即执行：无新卡死文档且三把节流均生效 -> 完全幂等零副作用
    clock[0] = 2060.0
    stats2 = await index_sweeper.sweep_once(session_factory=lambda: _fake_session)
    assert stats2 == {
        "stale_redispatched": 0,
        "revived": 0,
        "rolled": 0,
        "events_deleted": 0,
        "daily_deleted": 0,
        "versions_purged": 0,
        "generation_chunks_purged": 0,
        "reconcile_disagreements": 0,
    }
    assert len(_offline_dispatch.index.calls) == 2
