"""代落后扫描（现场九·第七步）：哪些篇会被重投、哪些不许被碰。

## 为什么这些用例值得写

这一步会在**夜里自动重算**别人的库。判据写宽一格，代价就是「某天早上发现全库被重算过」；
写窄一格，症状则完全相反——界面说「12 篇待更新」，而它们永远等不到那一夜。两种错都不会
报错，所以判据必须逐条钉住。

## 判据是三条的并集

1. 从没记过切块参数指纹（`settings_hash IS NULL`）；
2. 记下的指纹与**库当前设置**不一致（改过设置没重建）；
3. 压根没有产物（`current_index_generation IS NULL`）——只比指纹会漏掉这一批：一篇从来没
   建成的 `SUCCESS` 文档，指纹可能恰好等于库当前设置（迁移回填就是按生效版本的参数算的），
   于是它永远不在「待更新」里，也永远不在检索结果里。

只数 `SUCCESS`：正在跑、排队、失败的篇本来就会被别的机制处理（再投一次只会撞状态 CAS）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.services import generation_sweep
from app.services.index_generation import settings_fingerprint
from tests.support.sqlite_schema import KNOWLEDGE_BASES_DDL

TENANT = "tenant_demo"
KB = "kb-1"

DOCUMENTS_DDL = """
CREATE TABLE documents (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    title VARCHAR(255) NOT NULL DEFAULT 't',
    content TEXT,
    source_type VARCHAR(32) NOT NULL DEFAULT 'markdown',
    source_filename VARCHAR(255),
    status INTEGER NOT NULL DEFAULT 1,
    current_version INTEGER NOT NULL DEFAULT 1,
    current_index_generation INTEGER,
    settings_hash VARCHAR(64),
    token_count INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""

#: 库当前设置（`build_params_of` 的缺省输出）对应的指纹：与迁移回填时的算法同一个函数。
CURRENT = settings_fingerprint(
    {
        "split_strategy": "structure",
        "chunk_size": 512,
        "chunk_overlap": 50,
        "section_part_max_chars": 2000,
    }
)

#: 「改过设置」之后的指纹：片大小不同。
OTHER = settings_fingerprint(
    {
        "split_strategy": "structure",
        "chunk_size": 300,
        "chunk_overlap": 50,
        "section_part_max_chars": 2000,
    }
)


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.execute(text(KNOWLEDGE_BASES_DDL))
        await connection.execute(text(DOCUMENTS_DDL))
        await connection.execute(
            text(
                "INSERT INTO knowledge_bases (id, tenant_id, name, split_strategy, "
                "created_at, updated_at) VALUES (:id, :tenant, '库', 'structure', "
                "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            ),
            {"id": KB, "tenant": TENANT},
        )
    async with AsyncSession(engine) as db:
        try:
            yield db
        finally:
            await db.rollback()
    await engine.dispose()


async def _document(
    db: AsyncSession,
    document_id: str,
    *,
    status: int = 1,
    current_version: int = 1,
    settings_hash: str | None = CURRENT,
    generation: int | None = 1,
    kb_id: str = KB,
    tenant_id: str = TENANT,
) -> None:
    await db.execute(
        text(
            "INSERT INTO documents (id, tenant_id, kb_id, status, current_version, "
            "current_index_generation, settings_hash) VALUES "
            "(:id, :tenant, :kb, :status, :ver, :generation, :hash)"
        ),
        {
            "id": document_id,
            "tenant": tenant_id,
            "kb": kb_id,
            "status": status,
            "ver": current_version,
            "generation": generation,
            "hash": settings_hash,
        },
    )


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """把「置排队中」副作用换成记录器，守住服务层只准备不提交、不投递的边界。"""

    calls: list[dict] = []

    async def _prepare(_db, document_id: str, *, tenant_id: str, allow_success: bool) -> bool:
        calls.append(
            {"kind": "prepare", "document_id": document_id, "allow_success": allow_success}
        )
        return True

    monkeypatch.setattr(
        generation_sweep.document_repository, "prepare_for_indexing_async", _prepare
    )
    return calls


@pytest.mark.asyncio
async def test_a_document_whose_settings_hash_lags_is_redispatched(
    session: AsyncSession, queued: list[dict]
) -> None:
    """改过设置没重建：服务层只置排队中并返回待投递载荷，不越权 commit 或 enqueue。"""

    await _document(session, "doc-stale", current_version=3, settings_hash=OTHER)
    await session.commit()

    dispatches = await generation_sweep.redispatch_stale_documents(session)

    assert dispatches == [
        generation_sweep.StaleDocumentDispatch(
            document_id="doc-stale",
            tenant_id=TENANT,
            kb_id=KB,
            doc_version=3,
        )
    ]
    assert [call["kind"] for call in queued] == ["prepare"]
    assert queued[0]["allow_success"] is True, "要的正是「已经成功但产物过时」那一批"


@pytest.mark.asyncio
async def test_a_document_without_any_product_is_redispatched(
    session: AsyncSession, queued: list[dict]
) -> None:
    """指纹恰好对得上、但**一片产物都没有**：只比指纹的判据会漏掉它。"""

    await _document(session, "doc-empty", settings_hash=CURRENT, generation=None)
    await session.commit()

    assert len(await generation_sweep.redispatch_stale_documents(session)) == 1


@pytest.mark.asyncio
async def test_a_document_that_has_never_recorded_a_fingerprint_is_redispatched(
    session: AsyncSession, queued: list[dict]
) -> None:
    await _document(session, "doc-null", settings_hash=None)
    await session.commit()

    assert len(await generation_sweep.redispatch_stale_documents(session)) == 1


@pytest.mark.asyncio
async def test_an_up_to_date_document_is_left_alone(
    session: AsyncSession, queued: list[dict]
) -> None:
    """指纹一致且有产物：一个动作都不许发（否则每晚都在重算同一个库）。"""

    await _document(session, "doc-fresh", settings_hash=CURRENT, generation=3)
    await session.commit()

    assert await generation_sweep.redispatch_stale_documents(session) == []
    assert queued == []


@pytest.mark.asyncio
async def test_only_successful_documents_are_considered(
    session: AsyncSession, queued: list[dict]
) -> None:
    """排队中 / 索引中 / 失败的篇不许被这一步再投一次：它们的处置归别的机制。"""

    for index, status in enumerate((0, 2, 3, 4)):
        await _document(session, f"doc-{status}", status=status, settings_hash=OTHER)
    await session.commit()

    assert await generation_sweep.redispatch_stale_documents(session) == []
    assert queued == []


@pytest.mark.asyncio
async def test_documents_of_another_tenant_or_kb_are_not_touched(
    session: AsyncSession, queued: list[dict]
) -> None:
    """指纹按**库**算：别的库/别的租户的篇不许因为「属于某个算过的库」被顺手带上。"""

    await _document(session, "doc-foreign-tenant", settings_hash=OTHER, tenant_id="other-tenant")
    await _document(session, "doc-foreign-kb", settings_hash=OTHER, kb_id="kb-other")
    await session.commit()

    assert await generation_sweep.redispatch_stale_documents(session) == []
    assert queued == []


@pytest.mark.asyncio
async def test_the_nightly_budget_caps_the_batch(session: AsyncSession, queued: list[dict]) -> None:
    """一次最多 `limit` 篇：库里真有一千篇待更新时要跑二十晚，而不是一夜把队列堵死。

    留在后面的篇不是「丢了」——下一次运行还在原地等它（判据不消耗状态）。
    """

    for index in range(3):
        await _document(session, f"doc-{index}", settings_hash=OTHER)
    await session.commit()

    dispatches = await generation_sweep.redispatch_stale_documents(session, limit=2)
    assert [d.document_id for d in dispatches] == [
        "doc-0",
        "doc-1",
    ], "按 updated_at 升序取最早的那几篇，顺序稳定"


@pytest.mark.asyncio
async def test_a_document_that_was_just_claimed_is_skipped(
    session: AsyncSession, queued: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """置「排队中」失败 = 刚被别处抢先（人工重建 / 另一个清扫器）：跳过，不许重复投递。"""

    await _document(session, "doc-stale", settings_hash=OTHER)
    await session.commit()

    async def _refuse(_db, _document_id: str, *, tenant_id: str, allow_success: bool) -> bool:
        return False

    monkeypatch.setattr(generation_sweep.document_repository, "prepare_for_indexing_async", _refuse)

    assert await generation_sweep.redispatch_stale_documents(session) == []
    assert [call["kind"] for call in queued] == [], "抢不到就不投，避免重复消息"


@pytest.mark.asyncio
async def test_a_zero_budget_does_nothing(session: AsyncSession, queued: list[dict]) -> None:
    await _document(session, "doc-stale", settings_hash=OTHER)
    await session.commit()

    assert await generation_sweep.redispatch_stale_documents(session, limit=0) == []


@pytest.mark.asyncio
async def test_index_sweeper_commits_before_enqueue_and_sse_events_and_throttles_generation_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """清扫器统一拥有提交边界：先 commit，再按 LOW 优先级异步投递并广播 SSE（queued/failed），且节流代落后扫描。"""

    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from app.services.index_dispatch import DispatchPriority
    from app.tasks import index_sweeper

    events: list[dict] = []
    stale_doc = SimpleNamespace(
        id="doc-revive",
        tenant_id=TENANT,
        kb_id=KB,
        current_version=4,
        pending_version=None,
        redispatch_count=1,
    )
    doomed_doc = SimpleNamespace(
        id="doc-failed",
        tenant_id=TENANT,
        kb_id=KB,
        current_version=2,
        pending_version=None,
        redispatch_count=index_sweeper.MAX_LEASE_REDISPATCH,
    )

    @asynccontextmanager
    async def _fake_session():
        yield object()

    gen_calls = 0

    async def _stale_gen(_db) -> list[generation_sweep.StaleDocumentDispatch]:
        nonlocal gen_calls
        gen_calls += 1
        events.append({"kind": "prepare_stale"})
        return [
            generation_sweep.StaleDocumentDispatch(
                document_id="doc-stale-gen",
                tenant_id=TENANT,
                kb_id=KB,
                doc_version=3,
            )
        ]

    async def _list_stale_claims(_db, *, claimed_before) -> list:
        return [stale_doc, doomed_doc]

    async def _clear_claim(_db, document_id: str, *, tenant_id: str) -> None:
        events.append({"kind": "clear", "document_id": document_id, "tenant_id": tenant_id})

    async def _mark_failed(_db, document_id: str, *, tenant_id: str) -> None:
        events.append({"kind": "mark_failed", "document_id": document_id, "tenant_id": tenant_id})

    async def _commit(_db) -> None:
        events.append({"kind": "commit"})

    async def _enqueue(**kwargs) -> str:
        events.append({"kind": "enqueue", **kwargs})
        return "hatchet-run-sweep"

    async def _publish_event(**kwargs) -> None:
        events.append({"kind": "sse", **kwargs})

    async def _noop_rollup(**_kwargs) -> dict[str, int]:
        return {"rolled": 0}

    async def _noop_retention(**_kwargs) -> dict[str, int]:
        return {
            "events_deleted": 0,
            "daily_deleted": 0,
            "versions_purged": 0,
            "generation_chunks_purged": 0,
        }

    clock = [1000.0]
    monkeypatch.setattr(index_sweeper.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(index_sweeper, "_last_generation_sweep_at", None)
    monkeypatch.setattr(index_sweeper.generation_sweep, "redispatch_stale_documents", _stale_gen)
    monkeypatch.setattr(index_sweeper.document_repository, "list_stale_claims", _list_stale_claims)
    monkeypatch.setattr(index_sweeper.document_repository, "clear_stale_claim", _clear_claim)
    monkeypatch.setattr(index_sweeper.document_repository, "mark_stale_as_failed", _mark_failed)
    monkeypatch.setattr(index_sweeper, "async_commit_now", _commit)
    monkeypatch.setattr(index_sweeper, "enqueue_document", _enqueue)
    monkeypatch.setattr(index_sweeper.console_events, "publish_console_event", _publish_event)
    monkeypatch.setattr(index_sweeper, "rollup_usage_once", _noop_rollup)
    monkeypatch.setattr(index_sweeper, "retention_once", _noop_retention)

    stats = await index_sweeper.sweep_once(session_factory=lambda: _fake_session)

    assert stats["stale_redispatched"] == 1
    assert stats["revived"] == 1
    assert gen_calls == 1

    # 顺序：prepare_stale / clear / mark_failed 全部在 commit 之前，enqueue 与 sse 全部在 commit 之后
    kinds = [e["kind"] for e in events]
    commit_idx = kinds.index("commit")
    assert set(kinds[:commit_idx]) == {"prepare_stale", "clear", "mark_failed"}
    assert all(k in {"enqueue", "sse"} for k in kinds[commit_idx + 1 :])

    enqueues = [e for e in events if e["kind"] == "enqueue"]
    assert [(e["document_id"], e["doc_version"], e["priority"]) for e in enqueues] == [
        ("doc-stale-gen", 3, DispatchPriority.LOW),
        ("doc-revive", 4, DispatchPriority.LOW),
    ]
    assert all("queue" not in e for e in enqueues)

    sse_events = [e for e in events if e["kind"] == "sse"]
    assert [(e["document_id"], e["event_type"]) for e in sse_events] == [
        ("doc-stale-gen", "document.queued"),
        ("doc-failed", "document.failed"),
        ("doc-revive", "document.queued"),
    ]

    # 300 秒内再次 sweep_once：代落后扫描被单调时钟节流跳过
    clock[0] = 1060.0
    stats_throttled = await index_sweeper.sweep_once(session_factory=lambda: _fake_session)
    assert stats_throttled["stale_redispatched"] == 0
    assert gen_calls == 1

    # 经过 300 秒后再次 sweep_once：代落后扫描重新放行
    clock[0] = 1300.0
    stats_resumed = await index_sweeper.sweep_once(session_factory=lambda: _fake_session)
    assert stats_resumed["stale_redispatched"] == 1
    assert gen_calls == 2


@pytest.mark.asyncio
async def test_index_sweeper_commit_failure_prevents_enqueue_and_sse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """清扫器 commit 失败时绝不投递 Hatchet 任务或广播 SSE 事件。"""

    from contextlib import asynccontextmanager

    from app.tasks import index_sweeper

    side_effects: list[str] = []

    @asynccontextmanager
    async def _fake_session():
        yield object()

    async def _stale_gen(_db) -> list[generation_sweep.StaleDocumentDispatch]:
        return [
            generation_sweep.StaleDocumentDispatch(
                document_id="doc-stale",
                tenant_id=TENANT,
                kb_id=KB,
                doc_version=1,
            )
        ]

    async def _no_claims(_db, *, claimed_before) -> list:
        return []

    async def _boom_commit(_db) -> None:
        raise RuntimeError("commit failed")

    async def _enqueue(**_kw) -> None:
        side_effects.append("enqueue")

    monkeypatch.setattr(index_sweeper, "_last_generation_sweep_at", None)
    monkeypatch.setattr(index_sweeper.generation_sweep, "redispatch_stale_documents", _stale_gen)
    monkeypatch.setattr(index_sweeper.document_repository, "list_stale_claims", _no_claims)
    monkeypatch.setattr(index_sweeper, "async_commit_now", _boom_commit)
    monkeypatch.setattr(index_sweeper, "enqueue_document", _enqueue)

    async def _sse(**_kw) -> None:
        side_effects.append("sse")

    monkeypatch.setattr(index_sweeper.console_events, "publish_console_event", _sse)

    with pytest.raises(RuntimeError, match="commit failed"):
        await index_sweeper.sweep_once(session_factory=lambda: _fake_session)

    assert side_effects == []
