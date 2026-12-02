"""控制面只读 SSE 端点（``GET /console/events``，#285）。

复用控制面租户 Cookie 门禁（:func:`app.api.console_deps.require_console_tenant`）：
- 未登录 → ``20010``；管理员无租户身份 → ``20011``；
- 鉴权通过后即释放数据库会话，仅订阅当前登录租户的专属频道（``rag:events:tenant:{tenant_id}``）；
- 响应头带 ``X-Accel-Buffering: no``、``Cache-Control: no-cache``、``Connection: keep-alive``；
- 建立连接立即吐出 ``: connected\\n\\n`` 首帧刷新代理缓冲，每 25 秒发送 ``: ping\\n\\n`` 保活；
- 监听客户端断连（``request.is_disconnected()``）与应用生命周期停机信号（``shutdown_event``），
  确保 ``uvicorn`` / ``docker compose restart api`` 优雅退出零挂起。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import suppress

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.api.console_deps import require_console_tenant, tenant_id_of
from app.core.console_auth import ConsoleIdentity
from app.services.console_events import (
    ConsoleEventBroker,
    get_event_broker,
    get_shutdown_event,
)

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/console", tags=["console"])

#: SSE 心跳保活间隔（秒）：短于常见反向代理 60s 空闲断连阈值。
HEARTBEAT_INTERVAL_SECONDS: float = 25.0

#: 检查客户端断连的轮询步长（秒）：在不依赖额外并发任务的前提下及时感知断开。
DISCONNECT_POLL_SECONDS: float = 1.0


async def _next_event(stream: AsyncIterator[str]) -> str:
    """将 ``anext(stream)`` 包装成明确协程，供 ``asyncio.create_task`` 调度。"""

    return await anext(stream)


async def _sse_event_stream(
    *,
    request: Request,
    tenant_id: str,
    broker: ConsoleEventBroker,
    shutdown_event: asyncio.Event,
    heartbeat_interval: float,
    disconnect_poll: float,
) -> AsyncIterator[str]:
    """按租户频道产出 SSE 帧，响应心跳、客户端断连与进程停机信号。"""

    if shutdown_event.is_set() or await request.is_disconnected():
        return

    # 先完成订阅再吐出首帧 ``: connected``，消除「连接已建立但订阅尚未就绪」的竞态窗口。
    stream = broker.subscribe(tenant_id)
    next_msg: asyncio.Task[str] | None = None
    shutdown_wait: asyncio.Task[bool] | None = None
    last_heartbeat = time.monotonic()

    try:
        next_msg = asyncio.create_task(_next_event(stream))
        shutdown_wait = asyncio.create_task(shutdown_event.wait())
        await asyncio.sleep(0)
        yield ": connected\n\n"
        while not shutdown_event.is_set():
            if await request.is_disconnected():
                break
            if next_msg is None:
                next_msg = asyncio.create_task(_next_event(stream))
            remaining = max(0.01, heartbeat_interval - (time.monotonic() - last_heartbeat))
            wait_timeout = min(remaining, disconnect_poll)
            done, _ = await asyncio.wait(
                {next_msg, shutdown_wait},
                timeout=wait_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if shutdown_wait in done or shutdown_event.is_set():
                break
            if next_msg in done:
                try:
                    payload = next_msg.result()
                except StopAsyncIteration:
                    break
                finally:
                    next_msg = None
                yield f"data: {payload}\n\n"
                last_heartbeat = time.monotonic()
                continue
            if time.monotonic() - last_heartbeat >= heartbeat_interval:
                yield ": ping\n\n"
                last_heartbeat = time.monotonic()
    except asyncio.CancelledError:
        return
    except Exception as exc:  # noqa: BLE001 - Redis 异常时干净收尾，由前端降级按需轮询并重连
        logger.warning(
            "console sse stream closed due to broker error",
            tenant_id=tenant_id,
            error=type(exc).__name__,
        )
        return
    finally:
        for task in (next_msg, shutdown_wait):
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
        aclose = getattr(stream, "aclose", None)
        if callable(aclose):
            with suppress(Exception):
                await aclose()


@router.get(
    "/events",
    summary="控制面实时事件流（SSE，按租户隔离推送知识库与文档状态变更）",
)
async def stream_console_events(
    request: Request,
    identity: ConsoleIdentity = Depends(require_console_tenant),
) -> StreamingResponse:
    """建立租户专属只读 SSE 流；鉴权依赖在返回响应前自动释放数据库会话。"""

    tenant_id = tenant_id_of(identity)
    return StreamingResponse(
        _sse_event_stream(
            request=request,
            tenant_id=tenant_id,
            broker=get_event_broker(),
            shutdown_event=get_shutdown_event(),
            heartbeat_interval=HEARTBEAT_INTERVAL_SECONDS,
            disconnect_poll=DISCONNECT_POLL_SECONDS,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
