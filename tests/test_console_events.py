"""控制面实时事件总线（Redis Pub/Sub）与 SSE 端点验收测试（#285）。

测试接缝：
1. 事件总线与发布钩子：通过 ``set_event_broker`` 注入内存总线或故障替身，验证租户频道隔离、
   提交后发布/回滚不发、故障降级不阻断主业务，以及 Worker 与控制面各写路径的事件发射。
2. SSE 端点 ``GET /console/events``：通过真实 ASGI 边界验证租户 Cookie 鉴权（20010 / 20011）、
   流式响应头（``text/event-stream`` + ``X-Accel-Buffering: no``）、首帧连接确认、跨租户隔离、
   心跳帧与 ``shutdown_event`` 优雅退出不挂起。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from app.db.transaction import async_transaction
from app.services import console_events
from app.utils.status import DocumentStatus
from tests.fake_db import AsyncRecordingSession


@pytest.mark.asyncio
async def test_event_broker_isolates_tenants_and_swallows_publish_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """事件严格按租户隔离投递；发布器抛错时仅降级告警，不向上抛出异常。"""

    assert console_events.tenant_channel("t-alpha") == "rag:events:tenant:t-alpha"

    broker = console_events.InMemoryConsoleEventBroker()
    console_events.set_event_broker(broker)

    stream_a = broker.subscribe("t-alpha")
    stream_b = broker.subscribe("t-beta")

    recv_a = asyncio.create_task(anext(stream_a))
    recv_b = asyncio.create_task(anext(stream_b))
    await asyncio.sleep(0)

    await console_events.publish_console_event(
        tenant_id="t-alpha",
        event_type=console_events.EVENT_DOCUMENT_INDEXED,
        kb_id="kb-1",
        document_id="doc-1",
        status=int(DocumentStatus.SUCCESS),
    )

    raw_a = await asyncio.wait_for(recv_a, timeout=1.0)
    event = json.loads(raw_a)
    assert event["type"] == "document.indexed"
    assert event["kb_id"] == "kb-1"
    assert event["document_id"] == "doc-1"
    assert event["status"] == int(DocumentStatus.SUCCESS)
    assert "ts" in event
    assert "content" not in event
    assert not recv_b.done(), "不同租户绝不能收到彼此的推送事件"

    recv_b.cancel()
    with pytest.raises(asyncio.CancelledError):
        await recv_b
    await stream_a.aclose()
    await stream_b.aclose()

    class _ExplodingBroker:
        async def publish(self, tenant_id: str, payload: str) -> None:
            raise ConnectionError("redis down")

        async def subscribe(self, tenant_id: str):  # pragma: no cover
            if False:
                yield ""

    console_events.set_event_broker(_ExplodingBroker())
    # Redis 挂掉时发布必须静默降级，绝不中断业务主流程。
    await console_events.publish_console_event(
        tenant_id="t-alpha",
        event_type=console_events.EVENT_KB_CREATED,
        kb_id="kb-2",
    )


@pytest.mark.asyncio
async def test_schedule_console_event_fires_only_after_commit_and_not_on_rollback() -> None:
    """事件仅在数据库事务提交后发布，事务回滚时整批丢弃。"""

    broker = console_events.InMemoryConsoleEventBroker()
    console_events.set_event_broker(broker)

    db = AsyncRecordingSession()
    async with async_transaction(db):
        console_events.schedule_console_event(
            db,
            tenant_id="t-1",
            event_type=console_events.EVENT_KB_CREATED,
            kb_id="kb-commit",
        )
        assert broker.published == [], "事务提交前绝不能提前广播"
    assert len(broker.published) == 1
    tenant_id, raw = broker.published[0]
    assert tenant_id == "t-1"
    assert json.loads(raw)["kb_id"] == "kb-commit"

    broker.published.clear()
    with pytest.raises(RuntimeError, match="boom"):
        async with async_transaction(db):
            console_events.schedule_console_event(
                db,
                tenant_id="t-1",
                event_type=console_events.EVENT_KB_DELETED,
                kb_id="kb-rollback",
            )
            raise RuntimeError("boom")
    assert broker.published == [], "回滚后不得发出幽灵事件"


@pytest.mark.asyncio
async def test_redis_event_broker_uses_async_redis_client() -> None:
    """生产 Redis 事件总线走异步 Redis 客户端，频道名为 ``rag:events:tenant:{tenant_id}``。"""

    from app.core.redis_client import reset_redis_client, set_redis_client

    published: list[tuple[str, str]] = []
    unsubscribed: list[str] = []
    closed = False

    class _FakePubSub:
        def __init__(self) -> None:
            self.subscribed: list[str] = []
            self._queue: list[dict[str, Any]] = [
                {
                    "type": "message",
                    "channel": "rag:events:tenant:t-9",
                    "data": '{"type":"kb.created"}',
                }
            ]

        async def subscribe(self, channel: str) -> None:
            self.subscribed.append(channel)

        async def get_message(
            self, *, ignore_subscribe_messages: bool = True, timeout: float = 1.0
        ) -> dict[str, Any] | None:
            if self._queue:
                return self._queue.pop(0)
            await asyncio.sleep(0.01)
            return None

        async def unsubscribe(self, channel: str) -> None:
            unsubscribed.append(channel)

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    class _FakeAsyncRedis:
        def __init__(self) -> None:
            self.pubsub_instance = _FakePubSub()

        async def publish(self, channel: str, payload: str) -> int:
            published.append((channel, payload))
            return 1

        def pubsub(self) -> _FakePubSub:
            return self.pubsub_instance

    fake = _FakeAsyncRedis()
    set_redis_client(fake)
    try:
        broker = console_events.RedisConsoleEventBroker()
        await broker.publish("t-9", '{"type":"kb.created"}')
        assert published == [("rag:events:tenant:t-9", '{"type":"kb.created"}')]

        stream = broker.subscribe("t-9")
        msg = await asyncio.wait_for(anext(stream), timeout=1.0)
        assert msg == '{"type":"kb.created"}'
        await stream.aclose()
        assert fake.pubsub_instance.subscribed == ["rag:events:tenant:t-9"]
        assert unsubscribed == ["rag:events:tenant:t-9"]
        assert closed is True
    finally:
        reset_redis_client()


@pytest.mark.asyncio
async def test_worker_indexing_and_mark_failed_publish_tenant_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worker Tx1 抢占、Tx2 提交成功与 _mark_failed 均在提交后发射租户事件。"""

    from types import SimpleNamespace

    from app.db.base import now
    from app.providers.parsers.base import ParsedDocument
    from app.repositories import document_repository
    from app.services import indexing_service
    from app.services.indexing_service import IndexingService
    from app.tasks import indexing as indexing_task
    from app.utils.text_splitter import SplitPiece
    from tests.test_indexing_dual_write import (
        _FakeSession,
        _RecordingStore,
    )

    broker = console_events.InMemoryConsoleEventBroker()
    console_events.set_event_broker(broker)

    doc = SimpleNamespace(
        id="doc-evt-1",
        tenant_id="t-worker",
        kb_id="kb-w1",
        title="指南",
        content="正文内容",
        source_type="markdown",
        source_file_path=None,
        source_filename=None,
        status=int(DocumentStatus.QUEUED),
        current_version=1,
        pending_version=None,
        current_index_generation=None,
        index_claimed_at=None,
        error_message=None,
    )

    async def _get_doc(_db: Any, _doc_id: str) -> Any:
        return doc

    async def _claim(*_a: Any, **_kw: Any) -> Any:
        return now()

    async def _holds(*_a: Any, **_kw: Any) -> bool:
        return True

    async def _noop_async(*_a: Any, **_kw: Any) -> Any:
        return None

    async def _update_status(*_a: Any, **_kw: Any) -> int:
        return 1

    monkeypatch.setattr(document_repository, "get_by_id", _get_doc)
    monkeypatch.setattr(document_repository, "try_claim_for_indexing_async", _claim)
    monkeypatch.setattr(document_repository, "holds_index_claim_async", _holds)
    monkeypatch.setattr(document_repository, "update_status", _update_status)
    monkeypatch.setattr(document_repository, "update_token_count", _noop_async)
    monkeypatch.setattr(document_repository, "advance_index_generation", _noop_async)
    monkeypatch.setattr(document_repository, "release_index_claim_async", _noop_async)
    monkeypatch.setattr(
        indexing_service.document_version_repository,
        "get_by_version",
        _noop_async,
    )
    monkeypatch.setattr(
        indexing_service.document_version_repository,
        "create",
        _noop_async,
    )
    monkeypatch.setattr(
        indexing_service.knowledge_base_repository,
        "get_settings_fingerprint",
        _noop_async,
    )
    monkeypatch.setattr(
        indexing_service,
        "prepare_document_content",
        lambda _d, reparse=False: ParsedDocument(
            content="正文内容", source_type="markdown", metadata={}
        ),
    )

    class _OneSplitter:
        def split(self, text: str) -> list[SplitPiece]:
            return [SplitPiece(text=text, metadata={"heading_path": ""})]

    class _OneEmbedder:
        async def embed_texts(self, texts: list[str]) -> list[list[float]]:
            return [[0.1, 0.2] for _ in texts]

    store = _RecordingStore(calls=[])
    service = IndexingService(
        splitter=_OneSplitter(),  # type: ignore[arg-type]
        embeddings=_OneEmbedder(),  # type: ignore[arg-type]
        stores=[store],  # type: ignore[list-item]
        heartbeat_session_factory=lambda: _FakeSession(),  # type: ignore[arg-type,return-value]
    )

    db = _FakeSession()
    count = await service.index_existing_document(db, "doc-evt-1")  # type: ignore[arg-type]
    assert count == 1

    events = [json.loads(raw) for t, raw in broker.published if t == "t-worker"]
    assert [e["type"] for e in events] == ["document.processing", "document.indexed"]
    assert events[0]["kb_id"] == "kb-w1"
    assert events[0]["document_id"] == "doc-evt-1"
    assert events[0]["status"] == int(DocumentStatus.PROCESSING)
    assert events[1]["status"] == int(DocumentStatus.SUCCESS)

    broker.published.clear()
    await indexing_task._mark_failed(db, "doc-evt-1", RuntimeError("boom"))  # type: ignore[arg-type]
    failed_events = [json.loads(raw) for t, raw in broker.published if t == "t-worker"]
    assert len(failed_events) == 1
    assert failed_events[0]["type"] == "document.failed"
    assert failed_events[0]["kb_id"] == "kb-w1"
    assert failed_events[0]["document_id"] == "doc-evt-1"
    assert failed_events[0]["status"] == int(DocumentStatus.FAILED)


@pytest.mark.asyncio
async def test_console_write_services_publish_events_after_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """控制面与文档服务的写操作在事务提交后发布对应租户事件。"""

    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.core.console_auth import ConsoleIdentity
    from app.models.plan import PLAN_PRO, PLAN_PRESETS
    from app.services import console_kb_service, document_service, document_version_service
    from tests.fake_db import MemoryPlanCache

    broker = console_events.InMemoryConsoleEventBroker()
    console_events.set_event_broker(broker)

    actor = ConsoleIdentity(
        account_id="acc-1",
        username="alice",
        role="tenant",
        tenant_id="t-write",
    )
    kb = SimpleNamespace(
        id="kb-1",
        tenant_id="t-write",
        name="手册",
        description=None,
        split_strategy="structure",
        allowed_formats=["markdown"],
        settings={"chunk_size": 512, "chunk_overlap": 50, "section_part_max_chars": 2000},
        created_at=datetime.now(UTC),
    )
    doc = SimpleNamespace(
        id="doc-1",
        tenant_id="t-write",
        kb_id="kb-1",
        title="第一章",
        content="旧正文",
        source_type="markdown",
        source_file_path=None,
        source_filename=None,
        status=int(DocumentStatus.SUCCESS),
        current_version=1,
        pending_version=None,
        index_claimed_at=None,
        error_message=None,
    )

    async def _noop(*_a: Any, **_kw: Any) -> Any:
        return None

    async def _zero(*_a: Any, **_kw: Any) -> int:
        return 0

    async def _true(*_a: Any, **_kw: Any) -> bool:
        return True

    async def _empty_list(*_a: Any, **_kw: Any) -> list[Any]:
        return []

    monkeypatch.setattr(console_kb_service, "append_audit", _noop)
    monkeypatch.setattr(
        console_kb_service,
        "_plan_for_tenant",
        lambda *_a, **_kw: _async_val(PLAN_PRESETS[PLAN_PRO]),
    )
    monkeypatch.setattr(console_kb_service, "_tenant_plan_id", lambda *_a, **_kw: _async_val(1))
    monkeypatch.setattr(
        console_kb_service.plan_service,
        "resolve_plan",
        lambda *_a, **_kw: _async_val(PLAN_PRESETS[PLAN_PRO]),
    )
    monkeypatch.setattr(console_kb_service.knowledge_base_repository, "create", _noop)
    monkeypatch.setattr(
        console_kb_service.knowledge_base_repository,
        "get_by_id_for_tenant",
        lambda *_a, **_kw: _async_val(kb),
    )
    monkeypatch.setattr(console_kb_service.static_quota, "ensure_kb_quota", _noop)
    monkeypatch.setattr(console_kb_service.static_quota, "ensure_kb_token_quota", _noop)
    monkeypatch.setattr(console_kb_service.chunk_ledger, "ensure_chunk_daily_quota", _noop)
    monkeypatch.setattr(console_kb_service.document_repository, "count_by_kb", _zero)
    monkeypatch.setattr(
        console_kb_service.document_repository,
        "get_by_id_for_tenant_async",
        lambda *_a, **_kw: _async_val(doc),
    )
    monkeypatch.setattr(console_kb_service.document_repository, "prepare_for_indexing_async", _true)
    monkeypatch.setattr(
        console_kb_service.document_repository,
        "count_stale_for_rebuild",
        lambda *_a, **_kw: _async_val(1),
    )
    monkeypatch.setattr(
        console_kb_service.document_repository,
        "list_stale_for_rebuild",
        lambda *_a, **_kw: _async_val([doc]),
    )
    monkeypatch.setattr(console_kb_service, "purge_document_chunks", _noop)
    monkeypatch.setattr(
        console_kb_service.document_version_repository, "source_file_paths", _empty_list
    )
    monkeypatch.setattr(
        console_kb_service.document_version_repository, "delete_for_document", _noop
    )

    monkeypatch.setattr(document_service, "ensure_visible", lambda *_a, **_kw: _async_val(kb))
    monkeypatch.setattr(document_service.static_quota, "ensure_upload_quota", _noop)
    monkeypatch.setattr(document_service.document_repository, "create", _noop)

    monkeypatch.setattr(
        document_version_service.document_repository,
        "get_by_id_for_tenant_async",
        lambda *_a, **_kw: _async_val(doc),
    )
    monkeypatch.setattr(
        document_version_service.document_repository,
        "lock_for_version",
        lambda *_a, **_kw: _async_val(doc),
    )
    monkeypatch.setattr(
        document_version_service.knowledge_base_repository,
        "get_by_id_for_tenant",
        lambda *_a, **_kw: _async_val(kb),
    )
    monkeypatch.setattr(
        document_version_service.document_version_repository,
        "get_by_version",
        lambda _db, _doc_id, v: _async_val(
            SimpleNamespace(version=v, checksum="old-sum", content="旧正文", source_file_path=None)
        ),
    )
    monkeypatch.setattr(
        document_version_service.document_version_repository,
        "max_version",
        lambda *_a, **_kw: _async_val(1),
    )
    monkeypatch.setattr(document_version_service.document_version_repository, "create", _noop)

    db = AsyncRecordingSession()
    cache = MemoryPlanCache()

    # 1. 建库
    async with async_transaction(db):
        await console_kb_service.create_kb(
            db,
            tenant_id="t-write",
            actor=actor,
            cache=cache,
            name="新库",
            description=None,
            split_strategy="structure",
            chunk_size=512,
            section_part_max_chars=2000,
            allowed_formats=["markdown"],
        )
    # 2. 改设置
    async with async_transaction(db):
        await console_kb_service.update_kb_settings(
            db,
            tenant_id="t-write",
            kb_id="kb-1",
            actor=actor,
            request_id=None,
            split_strategy=None,
            chunk_size=None,
            section_part_max_chars=None,
            confirmed=False,
            name="改名库",
        )
    # 3. 上传文档
    async with async_transaction(db):
        await console_kb_service.upload_document(
            db,
            tenant_id="t-write",
            kb_id="kb-1",
            actor=actor,
            cache=cache,
            title="新文档",
            content="内容",
        )
    # 4. 新建版本
    async with async_transaction(db):
        await console_kb_service.create_document_version(
            db,
            tenant_id="t-write",
            document_id="doc-1",
            actor=actor,
            content="更新后的正文内容",
        )
    # 5. 回滚版本
    doc.current_version = 2
    doc.status = int(DocumentStatus.SUCCESS)
    async with async_transaction(db):
        await console_kb_service.rollback_document(
            db,
            tenant_id="t-write",
            document_id="doc-1",
            version=1,
            actor=actor,
            cache=cache,
            request_id=None,
        )
    # 6. 单文档重建
    doc.status = int(DocumentStatus.SUCCESS)
    async with async_transaction(db):
        await console_kb_service.reindex_document(
            db,
            tenant_id="t-write",
            document_id="doc-1",
            reparse=False,
            force=True,
            actor=actor,
            cache=cache,
            request_id=None,
        )
    # 7. 整库重建
    async with async_transaction(db):
        await console_kb_service.rebuild_kb(
            db,
            tenant_id="t-write",
            kb_id="kb-1",
            actor=actor,
            request_id=None,
        )
    # 8. 删文档
    doc.status = int(DocumentStatus.SUCCESS)
    async with async_transaction(db):
        await console_kb_service.delete_document(
            db, tenant_id="t-write", document_id="doc-1", actor=actor
        )
    # 9. 删空库
    async with async_transaction(db):
        await console_kb_service.delete_empty_kb(db, tenant_id="t-write", kb_id="kb-1", actor=actor)

    types = [json.loads(raw)["type"] for t, raw in broker.published if t == "t-write"]
    assert types == [
        "kb.created",
        "kb.updated",
        "document.queued",
        "document.queued",
        "document.queued",
        "document.queued",
        "kb.rebuilt",
        "document.deleted",
        "kb.deleted",
    ]


async def _async_val(value: Any) -> Any:
    return value


def test_sse_endpoint_enforces_console_tenant_auth() -> None:
    """GET /console/events 严守租户 Cookie 门禁：未登录 20010、管理员无租户 20011。"""

    import importlib

    from fastapi.testclient import TestClient

    from app.api.console_deps import get_console_account
    from app.core.console_auth import ConsoleIdentity

    main = importlib.import_module("app.main")
    client = TestClient(main.app)

    # 1. 未带 Cookie → 20010（未授权）
    unauth = client.get("/console/events")
    assert unauth.status_code == 200
    assert unauth.json()["code"] == 20010

    # 2. 管理员账号（无 tenant_id）→ 20011（禁止访问）
    main.app.dependency_overrides[get_console_account] = lambda: ConsoleIdentity(
        account_id="admin-1",
        username="admin",
        role="admin",
        tenant_id=None,
    )
    try:
        admin_resp = client.get("/console/events")
        assert admin_resp.status_code == 200
        assert admin_resp.json()["code"] == 20011
    finally:
        main.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_sse_endpoint_streams_tenant_events_heartbeat_and_exits_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SSE 端点（真实 ASGI 边界）：非缓冲响应头、首帧 : connected、租户隔离、心跳与停机即退。"""

    import importlib

    from app.api.console_deps import get_console_account
    from app.core.console_auth import ConsoleIdentity

    main = importlib.import_module("app.main")
    events_route = importlib.import_module("app.api.routes.console_events")
    monkeypatch.setattr(events_route, "HEARTBEAT_INTERVAL_SECONDS", 0.08)
    monkeypatch.setattr(events_route, "DISCONNECT_POLL_SECONDS", 0.05)

    broker = console_events.InMemoryConsoleEventBroker()
    console_events.set_event_broker(broker)
    console_events.reset_shutdown_event()

    main.app.dependency_overrides[get_console_account] = lambda: ConsoleIdentity(
        account_id="u-1",
        username="alice",
        role="tenant",
        tenant_id="tenant-a",
    )

    sent: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    disconnected = asyncio.Event()

    async def _receive() -> dict[str, Any]:
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def _send(message: dict[str, Any]) -> None:
        sent.put_nowait(message)

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/console/events",
        "raw_path": b"/console/events",
        "query_string": b"",
        "headers": [(b"x-request-id", b"sse-req-42")],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }

    app_task = asyncio.create_task(main.app(scope, _receive, _send))
    try:
        # 1. 响应头立即返回且含 X-Accel-Buffering: no 与 x-request-id
        start_msg = await asyncio.wait_for(sent.get(), timeout=2.0)
        assert start_msg["type"] == "http.response.start"
        assert start_msg["status"] == 200
        headers = {k.lower(): v for k, v in start_msg["headers"]}
        assert headers[b"content-type"].startswith(b"text/event-stream")
        assert headers[b"x-accel-buffering"] == b"no"
        assert headers[b"cache-control"] == b"no-cache"
        assert headers[b"x-request-id"] == b"sse-req-42"

        # 2. 首帧应立即收到 : connected\n\n
        first_body = await asyncio.wait_for(sent.get(), timeout=2.0)
        assert first_body["type"] == "http.response.body"
        assert first_body["body"] == b": connected\n\n"
        assert first_body.get("more_body", False) is True

        # 3. 同时向其他租户和当前租户发事件：只应收到 tenant-a 的事件
        await console_events.publish_console_event(
            tenant_id="tenant-b",
            event_type=console_events.EVENT_KB_CREATED,
            kb_id="kb-other",
        )
        await console_events.publish_console_event(
            tenant_id="tenant-a",
            event_type=console_events.EVENT_DOCUMENT_INDEXED,
            kb_id="kb-mine",
            document_id="doc-9",
            status=int(DocumentStatus.SUCCESS),
        )

        got_data: dict[str, Any] | None = None
        got_ping = False
        for _ in range(30):
            if got_data is not None and got_ping:
                break
            msg = await asyncio.wait_for(sent.get(), timeout=2.0)
            if msg["type"] != "http.response.body":
                continue
            text = msg.get("body", b"").decode("utf-8")
            for line in text.splitlines():
                if line.startswith("data: "):
                    payload = json.loads(line[len("data: ") :])
                    assert payload["kb_id"] != "kb-other", "禁止跨租户泄漏事件"
                    got_data = payload
                elif line == ": ping":
                    got_ping = True

        assert got_ping is True, "应在心跳间隔内收到 : ping 帧"
        assert got_data is not None, "应收到当前租户的实时事件"
        assert got_data["type"] == "document.indexed"
        assert got_data["kb_id"] == "kb-mine"
        assert got_data["document_id"] == "doc-9"
        assert got_data["status"] == int(DocumentStatus.SUCCESS)

        # 4. 触发停机信号：流必须立即干净结束，不挂起
        console_events.signal_shutdown()
        await asyncio.wait_for(app_task, timeout=2.0)
    finally:
        if not app_task.done():
            console_events.signal_shutdown()
            disconnected.set()
            app_task.cancel()
            with pytest.raises((asyncio.CancelledError, Exception)):
                await app_task
        main.app.dependency_overrides.clear()
        console_events.reset_shutdown_event()


@pytest.mark.asyncio
async def test_app_lifespan_signals_sse_shutdown_on_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """应用 lifespan 退出时必须触发停机信号，保证 uvicorn / docker compose 重启不阻塞。"""

    import importlib

    main = importlib.import_module("app.main")
    monkeypatch.setattr(main.tokenizer, "verify_ready", lambda: None)

    class _NoopWarmer:
        async def embed_query(self, _text: str) -> list[float]:
            return [0.0]

    monkeypatch.setattr(main, "get_embedding_provider", lambda: _NoopWarmer())

    async with main.app_lifespan(main.app):
        event = console_events.get_shutdown_event()
        assert not event.is_set()
    assert event.is_set(), "app_lifespan 退出时必须置位停机信号"


@pytest.mark.asyncio
async def test_app_lifespan_chains_signals_for_sse_shutdown_and_restores_handlers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """lifespan 注册的 SIGINT/SIGTERM 钩子必须先置位 SSE 停机信号再链式调用原处理器，并在退出时恢复。"""

    import importlib
    import signal

    main = importlib.import_module("app.main")
    monkeypatch.setattr(main.tokenizer, "verify_ready", lambda: None)

    class _NoopWarmer:
        async def embed_query(self, _text: str) -> list[float]:
            return [0.0]

    monkeypatch.setattr(main, "get_embedding_provider", lambda: _NoopWarmer())

    chained_calls: list[int] = []

    def _previous_handler(signum: int, _frame: Any) -> None:
        assert console_events.get_shutdown_event().is_set(), (
            "链式调用前必须先置位 SSE 停机信号，打断 uvicorn 优雅停机遇锁"
        )
        chained_calls.append(signum)

    orig_sigint = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, _previous_handler)
    try:
        async with main.app_lifespan(main.app):
            installed = signal.getsignal(signal.SIGINT)
            assert callable(installed)
            assert installed is not _previous_handler
            assert not console_events.get_shutdown_event().is_set()

            installed(signal.SIGINT, None)
            assert console_events.get_shutdown_event().is_set()
            assert chained_calls == [signal.SIGINT]

        assert signal.getsignal(signal.SIGINT) is _previous_handler, (
            "lifespan 退出后必须原样恢复进入前的信号处理器"
        )
    finally:
        signal.signal(signal.SIGINT, orig_sigint)


def test_docker_compose_api_has_graceful_shutdown_timeout() -> None:
    """deploy/docker-compose.yml 的 api 服务必须配置 --timeout-graceful-shutdown 5。"""

    from pathlib import Path

    compose = (Path(__file__).resolve().parents[1] / "deploy" / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    api_pos = compose.find("\n  api:\n")
    frontend_pos = compose.find("\n  frontend:\n")
    assert api_pos != -1 and frontend_pos != -1
    api_block = compose[api_pos:frontend_pos]
    assert '"--timeout-graceful-shutdown"' in api_block
    assert '"5"' in api_block


def test_nginx_config_has_unbuffered_sse_proxy_before_console_prefix() -> None:
    """deploy/nginx.conf 必须在 /console/ 之前配置非缓冲的 = /console/events 代理块。"""

    from pathlib import Path

    conf = (Path(__file__).resolve().parents[1] / "deploy" / "nginx.conf").read_text(
        encoding="utf-8"
    )
    sse_pos = conf.find("location = /console/events")
    console_pos = conf.find("location /console/")
    assert sse_pos != -1, "缺少 location = /console/events"
    assert console_pos != -1
    assert sse_pos < console_pos, "= /console/events 必须位于 /console/ 之前"

    block = conf[sse_pos:console_pos]
    for required in (
        "proxy_pass $api_upstream;",
        "proxy_http_version 1.1;",
        'proxy_set_header Connection "";',
        "proxy_buffering off;",
        "proxy_cache off;",
        "proxy_read_timeout 3600s;",
        "proxy_send_timeout 3600s;",
    ):
        assert required in block, f"Nginx SSE 代理块缺少指令：{required}"
