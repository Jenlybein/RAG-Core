"""控制面租户级实时事件总线（Redis Pub/Sub + 可注入内存替身，#285）。

所有知识库与文档状态变更（上传、版本更新、回滚、单篇/全库重建、删除、知识库建删改，
以及 Worker 的 Tx1 抢占、Tx2 提交生效与失败留痕）仅在**数据库事务提交之后**发布极简
JSON 信号（``type`` / ``kb_id`` / ``document_id?`` / ``status?`` / ``ts``），绝不携带
文档正文或密钥，且发布失败仅记录警告、绝不阻断业务主流程。

生产默认走既有异步 Redis 客户端（:func:`app.core.redis_client.get_redis_client`），频道为
``rag:events:tenant:{tenant_id}``；离线测试通过 :func:`set_event_broker` 注入
:class:`InMemoryConsoleEventBroker` 即可零外部依赖验证全链路推送与租户隔离。
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import suppress
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final, Protocol

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis_client import get_redis_client
from app.db.transaction import after_commit, current

logger = structlog.get_logger(__name__)

CHANNEL_PREFIX: Final[str] = "rag:events:tenant:"

EVENT_DOCUMENT_QUEUED: Final[str] = "document.queued"
EVENT_DOCUMENT_PROCESSING: Final[str] = "document.processing"
EVENT_DOCUMENT_INDEXED: Final[str] = "document.indexed"
EVENT_DOCUMENT_FAILED: Final[str] = "document.failed"
EVENT_DOCUMENT_DELETED: Final[str] = "document.deleted"
EVENT_KB_CREATED: Final[str] = "kb.created"
EVENT_KB_UPDATED: Final[str] = "kb.updated"
EVENT_KB_REBUILT: Final[str] = "kb.rebuilt"
EVENT_KB_DELETED: Final[str] = "kb.deleted"


def tenant_channel(tenant_id: str) -> str:
    """租户专属 Pub/Sub 频道名：不同租户严格物理隔离。"""

    return f"{CHANNEL_PREFIX}{tenant_id}"


class ConsoleEventBroker(Protocol):
    """控制面租户事件的发布/订阅协议接缝。"""

    async def publish(self, tenant_id: str, payload: str) -> None: ...

    def subscribe(self, tenant_id: str) -> AsyncIterator[str]: ...


class RedisConsoleEventBroker:
    """生产事件总线：基于既有 ``redis.asyncio`` 客户端的 Pub/Sub 实现。"""

    def __init__(self, *, poll_timeout: float = 1.0) -> None:
        self._poll_timeout = poll_timeout

    async def publish(self, tenant_id: str, payload: str) -> None:
        client = get_redis_client()
        await client.publish(tenant_channel(tenant_id), payload)

    async def subscribe(self, tenant_id: str) -> AsyncIterator[str]:
        client = get_redis_client()
        pubsub = client.pubsub()
        channel = tenant_channel(tenant_id)
        await pubsub.subscribe(channel)
        try:
            while True:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=self._poll_timeout,
                )
                if not message or message.get("type") != "message":
                    continue
                data = message.get("data")
                if isinstance(data, bytes):
                    yield data.decode("utf-8", errors="replace")
                elif data is not None:
                    yield str(data)
        finally:
            with suppress(Exception):
                await pubsub.unsubscribe(channel)
            aclose = getattr(pubsub, "aclose", None)
            if callable(aclose):
                with suppress(Exception):
                    await aclose()
            else:
                close = getattr(pubsub, "close", None)
                if callable(close):
                    with suppress(Exception):
                        result = close()
                        if asyncio.iscoroutine(result):
                            await result


class InMemoryConsoleEventBroker:
    """离线测试用内存事件总线：按 ``tenant_id`` 扇出至各订阅者的 ``asyncio.Queue``。"""

    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []
        self._subscribers: dict[str, set[asyncio.Queue[str]]] = defaultdict(set)

    async def publish(self, tenant_id: str, payload: str) -> None:
        self.published.append((tenant_id, payload))
        for queue in tuple(self._subscribers.get(tenant_id, ())):
            queue.put_nowait(payload)

    def subscribe(self, tenant_id: str) -> AsyncIterator[str]:
        # 同步立即注册队列：确保在发送 SSE 首帧 ``: connected`` 之前已完成订阅，
        # 避免客户端收到连接确认后立刻触发的写事件在订阅就绪前被丢弃。
        queue: asyncio.Queue[str] = asyncio.Queue()
        self._subscribers[tenant_id].add(queue)

        async def _iterate() -> AsyncIterator[str]:
            try:
                while True:
                    yield await queue.get()
            finally:
                subscribers = self._subscribers.get(tenant_id)
                if subscribers is not None:
                    subscribers.discard(queue)
                    if not subscribers:
                        self._subscribers.pop(tenant_id, None)

        return _iterate()


_broker: ConsoleEventBroker | None = None
_shutdown_event: asyncio.Event | None = None
_shutdown_loop: asyncio.AbstractEventLoop | None = None


def get_event_broker() -> ConsoleEventBroker:
    """取进程级事件总线（未注入时默认构造 :class:`RedisConsoleEventBroker`）。"""

    global _broker
    if _broker is None:
        _broker = RedisConsoleEventBroker()
    return _broker


def set_event_broker(broker: ConsoleEventBroker | None) -> None:
    """注入自定义事件总线（测试传入内存实现或故障替身）。"""

    global _broker
    _broker = broker


def reset_event_broker() -> None:
    """复位为默认 Redis 总线（下一次 ``get_event_broker`` 惰性构造）。"""

    set_event_broker(None)


def get_shutdown_event() -> asyncio.Event:
    """取当前应用生命周期的停机信号：SSE 生成器监听它以确保进程优雅退出不挂起。"""

    global _shutdown_event
    if _shutdown_event is None:
        _shutdown_event = asyncio.Event()
    return _shutdown_event


def signal_shutdown() -> None:
    """置位停机信号（由进程信号处理器与 ``app_lifespan`` 的 ``finally`` 调用）。

    同时通过 ``call_soon_threadsafe`` 唤醒正在等待 I/O 的事件循环，确保在
    ``SIGINT``/``SIGTERM`` 信号处理器里调用也能立刻唤醒所有挂起中的 SSE 生成器。
    """

    event = get_shutdown_event()
    event.set()
    loop = _shutdown_loop
    if loop is not None and not loop.is_closed():
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(event.set)


def reset_shutdown_event() -> None:
    """重建未置位的停机信号并记录当前事件循环（每次应用启动与测试清场时调用）。"""

    global _shutdown_event, _shutdown_loop
    _shutdown_event = asyncio.Event()
    _shutdown_loop = None
    with suppress(RuntimeError):
        _shutdown_loop = asyncio.get_running_loop()


def build_event_payload(
    *,
    event_type: str,
    kb_id: str,
    document_id: str | None = None,
    status: int | None = None,
) -> str:
    """构造轻量 JSON 通知体（不含文档正文与敏感字段）。"""

    body: dict[str, Any] = {
        "type": event_type,
        "kb_id": kb_id,
        "ts": datetime.now(UTC).isoformat(),
    }
    if document_id is not None:
        body["document_id"] = document_id
    if status is not None:
        body["status"] = int(status)
    return json.dumps(body, separators=(",", ":"))


async def publish_console_event(
    *,
    tenant_id: str,
    event_type: str,
    kb_id: str,
    document_id: str | None = None,
    status: int | None = None,
) -> None:
    """立即发布租户事件；总线故障时仅记录 warning 并静默降级，绝不中断主流程。"""

    payload = build_event_payload(
        event_type=event_type,
        kb_id=kb_id,
        document_id=document_id,
        status=status,
    )
    try:
        await get_event_broker().publish(tenant_id, payload)
    except Exception as exc:  # noqa: BLE001 - Redis 抖动时前端会自动降级按需轮询，绝不阻塞写主流程
        logger.warning(
            "console event publish failed",
            tenant_id=tenant_id,
            event_type=event_type,
            kb_id=kb_id,
            document_id=document_id,
            error=type(exc).__name__,
        )


def schedule_console_event(
    db: AsyncSession,
    *,
    tenant_id: str,
    event_type: str,
    kb_id: str,
    document_id: str | None = None,
    status: int | None = None,
) -> None:
    """登记在当前事务提交之后向租户频道发布轻量事件（回滚时整批丢弃）。

    若调用方传入的是脱离事务边界的纯单测替身（无 ``info`` 或无活动事务），安静跳过，
    确保不会在未提交前广播，也不会破坏只测参数校验的离线单测。
    """

    if not hasattr(db, "info") or current(db) is None:
        return
    after_commit(
        db,
        partial(
            publish_console_event,
            tenant_id=tenant_id,
            event_type=event_type,
            kb_id=kb_id,
            document_id=document_id,
            status=status,
        ),
    )
