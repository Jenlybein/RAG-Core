"""T1 Hatchet 运行时底座与原生异步任务分发契约的离线单元测试（#294）。

覆盖四条边界接缝：
1. 配置模型（``Settings``）：移除 Celery 配置，校验 Hatchet 凭据/TLS/并发槽约束；
2. Hatchet 客户端与单 Worker 入口（``app.hatchet_app``）：离线安全导入、启动前词表 Fail-Fast、
   关停时确定性释放异步数据库引擎与 HTTP 客户端；
3. 三条原生异步投递缝（``index_dispatch`` / ``eval_dispatch`` / ``side_evidence_dispatch``）：
   ``DispatchPriority``、``AsyncTaskPublisher``、``AsyncCancellableTaskPublisher`` 与
   ``HatchetTaskPublisher`` 适配器契约；
4. 离线测试夹具（``_offline_dispatch``）：自动向全部三槽注入异步记账替身。
"""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.core.config import Settings


class _DummyTaskInput(BaseModel):
    value: str


def _make_fake_jwt(
    *,
    tenant_id: str = "11111111-2222-3333-4444-555555555555",
    server_url: str = "http://hatchet.local:8888",
    grpc_address: str = "hatchet.local:7077",
) -> str:
    """构造满足 hatchet-sdk JWT 声明结构的离线测试凭据（不发网络请求）。"""

    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(
        b"="
    )
    payload = base64.urlsafe_b64encode(
        json.dumps(
            {
                "sub": tenant_id,
                "server_url": server_url,
                "grpc_broadcast_address": grpc_address,
            }
        ).encode()
    ).rstrip(b"=")
    return f"{header.decode()}.{payload.decode()}.test-signature"


class TestHatchetConfig:
    """接缝 1：配置模型已彻底切离 Celery，并强制校验 Hatchet 与并发槽边界。"""

    def test_settings_expose_hatchet_defaults_and_drop_celery_fields(self) -> None:
        cfg = Settings(_env_file=None)

        assert cfg.HATCHET_CLIENT_TOKEN == ""
        assert cfg.HATCHET_CLIENT_TOKEN_FILE == ""
        assert cfg.HATCHET_CLIENT_TLS_STRATEGY == "none"
        assert cfg.HATCHET_CLIENT_HOST_PORT == "localhost:7077"
        assert cfg.HATCHET_CLIENT_SERVER_URL == ""
        assert cfg.WORKER_SLOTS == 4
        assert cfg.TENANT_MAX_CONCURRENT_INDEX == 2
        assert not hasattr(cfg, "CELERY_BROKER_URL")
        assert not hasattr(cfg, "CELERY_RESULT_BACKEND")

    def test_tls_strategy_is_normalized_and_invalid_value_rejected(self) -> None:
        assert (
            Settings(
                _env_file=None, HATCHET_CLIENT_TLS_STRATEGY=" TLS "
            ).HATCHET_CLIENT_TLS_STRATEGY
            == "tls"
        )
        assert (
            Settings(_env_file=None, HATCHET_CLIENT_TLS_STRATEGY="MTLS").HATCHET_CLIENT_TLS_STRATEGY
            == "mtls"
        )
        assert (
            Settings(_env_file=None, HATCHET_CLIENT_TLS_STRATEGY="none").HATCHET_CLIENT_TLS_STRATEGY
            == "none"
        )

        with pytest.raises(ValidationError, match="HATCHET_CLIENT_TLS_STRATEGY"):
            Settings(_env_file=None, HATCHET_CLIENT_TLS_STRATEGY="ssl")

    def test_worker_slots_and_tenant_concurrency_bounds(self) -> None:
        cfg = Settings(_env_file=None, WORKER_SLOTS=3, TENANT_MAX_CONCURRENT_INDEX=3)
        assert cfg.WORKER_SLOTS == 3
        assert cfg.TENANT_MAX_CONCURRENT_INDEX == 3

        with pytest.raises(ValidationError, match="WORKER_SLOTS"):
            Settings(_env_file=None, WORKER_SLOTS=0, TENANT_MAX_CONCURRENT_INDEX=1)

        with pytest.raises(ValidationError, match="TENANT_MAX_CONCURRENT_INDEX"):
            Settings(_env_file=None, WORKER_SLOTS=4, TENANT_MAX_CONCURRENT_INDEX=0)

        with pytest.raises(ValidationError, match="TENANT_MAX_CONCURRENT_INDEX"):
            Settings(_env_file=None, WORKER_SLOTS=2, TENANT_MAX_CONCURRENT_INDEX=3)


class TestHatchetAppLifecycle:
    """接缝 2：Hatchet 客户端离线安全、单 Worker 词表 Fail-Fast 与关停确定性释放。"""

    def test_get_hatchet_is_offline_safe_without_token_and_uses_live_token_when_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app import hatchet_app
        from app.core.config import settings

        monkeypatch.setattr(settings, "HATCHET_CLIENT_TOKEN", "")
        monkeypatch.setattr(settings, "HATCHET_CLIENT_TLS_STRATEGY", "none")
        monkeypatch.setattr(settings, "HATCHET_CLIENT_HOST_PORT", "localhost:7077")
        hatchet_app.reset_hatchet()

        offline_client = hatchet_app.get_hatchet()
        assert not hatchet_app.has_live_token()
        assert offline_client.config.tls_config.strategy == "none"
        assert offline_client.config.host_port == "localhost:7077"

        live_jwt = _make_fake_jwt(tenant_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        monkeypatch.setattr(settings, "HATCHET_CLIENT_TOKEN", live_jwt)
        monkeypatch.setattr(settings, "HATCHET_CLIENT_HOST_PORT", "hatchet-lite:7077")
        hatchet_app.reset_hatchet()

        live_client = hatchet_app.get_hatchet()
        assert hatchet_app.has_live_token()
        assert live_client.tenant_id == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        assert live_client.config.host_port == "hatchet-lite:7077"

        hatchet_app.reset_hatchet()

    def test_build_client_config_forwards_server_url_override_when_non_empty(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app import hatchet_app

        live_jwt = _make_fake_jwt(server_url="http://localhost:8888")

        default_cfg = Settings(
            _env_file=None,
            HATCHET_CLIENT_TOKEN=live_jwt,
            HATCHET_CLIENT_SERVER_URL="",
        )
        default_client_cfg = hatchet_app.build_client_config(default_cfg)
        assert default_client_cfg.server_url == "http://localhost:8888"

        override_cfg = Settings(
            _env_file=None,
            HATCHET_CLIENT_TOKEN=live_jwt,
            HATCHET_CLIENT_HOST_PORT="hatchet-lite:7077",
            HATCHET_CLIENT_SERVER_URL="  http://hatchet-lite:8888  ",
        )
        override_client_cfg = hatchet_app.build_client_config(override_cfg)
        assert override_client_cfg.server_url == "http://hatchet-lite:8888"
        assert override_client_cfg.host_port == "hatchet-lite:7077"

    def test_token_file_fallback_and_env_precedence(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        from app import hatchet_app
        from app.core.config import settings

        missing_file = tmp_path / "missing-token"
        monkeypatch.setattr(settings, "HATCHET_CLIENT_TOKEN", "")
        monkeypatch.setattr(settings, "HATCHET_CLIENT_TOKEN_FILE", str(missing_file))
        hatchet_app.reset_hatchet()

        assert not hatchet_app.has_live_token()
        with pytest.raises(RuntimeError, match="HATCHET_CLIENT_TOKEN"):
            hatchet_app.require_live_token()

        # 空文件同样视为未配置
        token_file = tmp_path / "token"
        token_file.write_text("   \n\t  ", encoding="utf-8")
        monkeypatch.setattr(settings, "HATCHET_CLIENT_TOKEN_FILE", str(token_file))
        hatchet_app.reset_hatchet()
        assert not hatchet_app.has_live_token()

        # 非空文件生效（自动去除首尾空白与换行）
        file_jwt = _make_fake_jwt(tenant_id="12345678-1234-1234-1234-1234567890ab")
        token_file.write_text(f"  {file_jwt}\n", encoding="utf-8")
        hatchet_app.reset_hatchet()

        assert hatchet_app.has_live_token()
        assert hatchet_app.require_live_token() == file_jwt
        assert hatchet_app.get_hatchet().tenant_id == "12345678-1234-1234-1234-1234567890ab"

        # 显式环境变量 HATCHET_CLIENT_TOKEN 优先于文件
        env_jwt = _make_fake_jwt(tenant_id="fedcba98-7654-3210-fedc-ba9876543210")
        monkeypatch.setattr(settings, "HATCHET_CLIENT_TOKEN", env_jwt)
        hatchet_app.reset_hatchet()

        assert hatchet_app.require_live_token() == env_jwt
        assert hatchet_app.get_hatchet().tenant_id == "fedcba98-7654-3210-fedc-ba9876543210"
        hatchet_app.reset_hatchet()

    def test_build_worker_verifies_tokenizer_fail_fast_before_creating_worker(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app import hatchet_app
        from app.utils import tokenizer

        events: list[str] = []

        def _broken_tokenizer() -> None:
            events.append("verify_ready")
            raise RuntimeError("qwen tokenizer asset missing")

        monkeypatch.setattr(tokenizer, "verify_ready", _broken_tokenizer)

        with pytest.raises(RuntimeError, match="qwen tokenizer asset missing"):
            hatchet_app.build_worker(workflows=[])

        assert events == ["verify_ready"]

    def test_build_worker_registers_workflows_slots_and_lifespan(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app import hatchet_app
        from app.core.config import settings
        from app.utils import tokenizer

        verified: list[bool] = []
        monkeypatch.setattr(tokenizer, "verify_ready", lambda: verified.append(True))
        monkeypatch.setattr(settings, "WORKER_SLOTS", 6)

        client = hatchet_app.get_hatchet()

        @client.task(name="dummy-foundation-task", input_validator=_DummyTaskInput)
        async def _dummy_task(inp: _DummyTaskInput, _ctx: Any) -> dict[str, str]:
            return {"value": inp.value}

        worker = hatchet_app.build_worker(workflows=[_dummy_task], client=client)

        assert verified == [True]
        assert worker.name == hatchet_app.WORKER_NAME
        assert worker._slot_config["default"] == 6
        assert [wf.name for wf in worker._workflows] == ["dummy-foundation-task"]
        assert worker._lifespan is hatchet_app.worker_lifespan

    def test_run_worker_rejects_missing_live_token_before_starting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app import hatchet_app
        from app.core.config import settings
        from app.utils import tokenizer

        monkeypatch.setattr(tokenizer, "verify_ready", lambda: None)
        monkeypatch.setattr(settings, "HATCHET_CLIENT_TOKEN", "")

        with pytest.raises(RuntimeError, match="HATCHET_CLIENT_TOKEN"):
            hatchet_app.run_worker(workflows=[])

    @pytest.mark.asyncio
    async def test_worker_lifespan_disposes_engine_and_http_clients_even_when_dispose_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app import hatchet_app

        events: list[str] = []

        class _FailingEngine:
            async def dispose(self) -> None:
                events.append("engine.dispose")
                raise RuntimeError("boom during dispose")

        async def _fake_aclose() -> None:
            events.append("aclose_http_client")

        monkeypatch.setattr(hatchet_app, "aclose_http_client", _fake_aclose)

        lifespan_gen = hatchet_app.worker_lifespan(engine=_FailingEngine())  # type: ignore[arg-type]
        await anext(lifespan_gen)
        assert events == []

        with pytest.raises(StopAsyncIteration):
            await anext(lifespan_gen)

        assert events == ["engine.dispose", "aclose_http_client"]

    def test_task_specs_cover_all_four_background_task_modules(self) -> None:
        from app import hatchet_app

        assert hatchet_app.TASK_MODULES == (
            "app.tasks.indexing",
            "app.tasks.eval_tasks",
            "app.tasks.side_evidence",
            "app.tasks.index_sweeper",
        )

    def test_collect_workflows_validates_workflow_instances_and_run_worker_starts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import types

        from app import hatchet_app
        from app.core.config import settings
        from app.utils import tokenizer

        client = hatchet_app.get_hatchet()

        @client.task(name="collectable-task", input_validator=_DummyTaskInput)
        async def _collectable(inp: _DummyTaskInput, _ctx: Any) -> dict[str, str]:
            return {"value": inp.value}

        fake_mod = types.SimpleNamespace(good=_collectable, bad=object())
        monkeypatch.setattr(hatchet_app.importlib, "import_module", lambda _name: fake_mod)

        collected = hatchet_app.collect_workflows([("fake.mod", "good")])
        assert [wf.name for wf in collected] == ["collectable-task"]

        with pytest.raises(TypeError, match="Hatchet Workflow/Standalone"):
            hatchet_app.collect_workflows([("fake.mod", "bad")])

        started: list[str] = []

        class _FakeWorker:
            def start(self) -> None:
                started.append("started")

        monkeypatch.setattr(tokenizer, "verify_ready", lambda: started.append("tokenizer"))
        monkeypatch.setattr(settings, "HATCHET_CLIENT_TOKEN", _make_fake_jwt())
        monkeypatch.setattr(
            hatchet_app,
            "build_worker",
            lambda **_kwargs: _FakeWorker(),  # type: ignore[return-value]
        )

        hatchet_app.run_worker(workflows=[_collectable])
        assert started == ["tokenizer", "started"]


class TestAsyncDispatchContracts:
    """接缝 3 & 4：三条原生异步投递缝、Hatchet 适配器与离线三槽自动注入替身。"""

    def test_legacy_celery_dispatch_helpers_are_removed(self) -> None:
        from app.services import eval_dispatch, index_dispatch, side_evidence_dispatch

        assert not hasattr(index_dispatch, "enqueue_document_after_commit")
        assert not hasattr(index_dispatch, "TaskPublisher")
        assert not hasattr(eval_dispatch, "revoke_eval_run")
        assert not hasattr(eval_dispatch, "enqueue_eval_run_after_commit")
        assert not hasattr(eval_dispatch, "revoke_eval_run_after_commit")
        assert hasattr(side_evidence_dispatch, "enqueue_side_evidence")

    def test_offline_dispatch_fixture_injects_all_three_slots(self) -> None:
        from app.services import eval_dispatch, index_dispatch, side_evidence_dispatch

        assert index_dispatch.index_publisher_is_injected() is True
        assert eval_dispatch.eval_publisher_is_injected() is True
        assert side_evidence_dispatch.side_evidence_publisher_is_injected() is True

    @pytest.mark.asyncio
    async def test_enqueue_document_defaults_to_high_priority_and_accepts_low(
        self, _offline_dispatch: Any
    ) -> None:
        from app.services.index_dispatch import DispatchPriority, enqueue_document

        run_id_hi = await enqueue_document(
            document_id="doc-1",
            tenant_id="tenant-a",
            kb_id="kb-1",
            request_id="req-1",
            doc_version=2,
        )
        run_id_lo = await enqueue_document(
            document_id="doc-2",
            tenant_id="tenant-a",
            kb_id="kb-1",
            request_id=None,
            reparse=True,
            doc_version=1,
            allow_success=True,
            priority=DispatchPriority.LOW,
        )

        assert run_id_hi and run_id_hi != run_id_lo
        assert len(_offline_dispatch.index.calls) == 2

        first, second = _offline_dispatch.index.calls
        assert first["priority"] is DispatchPriority.HIGH
        assert first["payload"] == {
            "document_id": "doc-1",
            "tenant_id": "tenant-a",
            "kb_id": "kb-1",
            "request_id": "req-1",
            "reparse": False,
            "doc_version": 2,
            "allow_success": False,
        }
        assert "queue" not in first["payload"]

        assert second["priority"] is DispatchPriority.LOW
        assert second["payload"] == {
            "document_id": "doc-2",
            "tenant_id": "tenant-a",
            "kb_id": "kb-1",
            "request_id": None,
            "reparse": True,
            "doc_version": 1,
            "allow_success": True,
        }

    @pytest.mark.asyncio
    async def test_enqueue_document_rejects_removed_queue_kwarg(self) -> None:
        from app.services.index_dispatch import enqueue_document

        with pytest.raises(TypeError, match="queue"):
            await enqueue_document(  # type: ignore[call-arg]
                document_id="doc-1",
                tenant_id="tenant-a",
                kb_id="kb-1",
                request_id=None,
                queue="build",
            )

    @pytest.mark.asyncio
    async def test_eval_dispatch_enqueues_and_cancels_via_async_slot(
        self, _offline_dispatch: Any
    ) -> None:
        from app.services.eval_dispatch import cancel_eval_run, enqueue_eval_run

        run_id = await enqueue_eval_run(run_id="eval-run-1", resume=True)
        assert isinstance(run_id, str) and run_id
        assert _offline_dispatch.eval.calls == [
            {
                "payload": {"run_id": "eval-run-1", "resume": True},
                "priority": None,
                "run_id": run_id,
            }
        ]

        await cancel_eval_run(hatchet_run_id=run_id)
        await cancel_eval_run(hatchet_run_id="   ")
        assert _offline_dispatch.eval.cancelled == [run_id]

    @pytest.mark.asyncio
    async def test_side_evidence_dispatch_enqueues_via_async_slot(
        self, _offline_dispatch: Any
    ) -> None:
        from app.services.side_evidence_dispatch import enqueue_side_evidence

        run_id = await enqueue_side_evidence(
            run_id="se-1",
            out_dir="eval/runs/se-1",
            limit=10,
            tenant_id="tenant-a",
        )
        assert isinstance(run_id, str) and run_id
        assert _offline_dispatch.side_evidence.calls == [
            {
                "payload": {
                    "run_id": "se-1",
                    "out_dir": "eval/runs/se-1",
                    "limit": 10,
                    "tenant_id": "tenant-a",
                },
                "priority": None,
                "run_id": run_id,
            }
        ]

    @pytest.mark.asyncio
    async def test_hatchet_task_publisher_validates_input_passes_priority_and_cancels(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pydantic import TypeAdapter

        from app import hatchet_app
        from app.services.index_dispatch import (
            DispatchPriority,
            HatchetCancellableTaskPublisher,
        )

        dispatched: list[dict[str, Any]] = []
        cancelled: list[str] = []

        class _FakeRunRef:
            workflow_run_id = "wf-run-999"

        class _FakeStandalone:
            input_validator = TypeAdapter(_DummyTaskInput)

            async def aio_run(
                self,
                input: Any = None,
                *,
                wait_for_result: bool = True,
                priority: Any = None,
            ) -> Any:
                dispatched.append(
                    {
                        "input": input,
                        "wait_for_result": wait_for_result,
                        "priority": priority,
                    }
                )
                return _FakeRunRef()

        class _FakeRunsClient:
            async def aio_cancel(self, run_id: str) -> None:
                cancelled.append(run_id)

        class _FakeHatchetClient:
            runs = _FakeRunsClient()

        monkeypatch.setattr(hatchet_app, "get_hatchet", lambda: _FakeHatchetClient())

        publisher = HatchetCancellableTaskPublisher(_FakeStandalone())  # type: ignore[arg-type]
        returned_id = await publisher.aio_dispatch(
            {"value": "hello"}, priority=DispatchPriority.HIGH
        )

        assert returned_id == "wf-run-999"
        assert len(dispatched) == 1
        assert isinstance(dispatched[0]["input"], _DummyTaskInput)
        assert dispatched[0]["input"].value == "hello"
        assert dispatched[0]["wait_for_result"] is False
        assert dispatched[0]["priority"] == "HIGH"

        await publisher.aio_cancel("wf-run-999")
        assert cancelled == ["wf-run-999"]
