"""请求关联标识：纯 ASGI 中间件（``__call__(scope, receive, send)``）。

采用纯 ASGI 而非 Starlette ``BaseHTTPMiddleware``：控制面已接入长连接 SSE
（``GET /console/events``），纯 ASGI 在 ``http.response.start`` 阶段原地注入
``x-request-id``，逐帧透传响应体，零缓冲、无流式任务泄漏，且非 HTTP scope
（如 ``lifespan`` / ``websocket``）直接透传。

标识只进日志字段（``structlog.contextvars`` 绑定，由 T2 的
``merge_contextvars`` 带到每条记录）与响应头，绝不进响应体。
"""

from __future__ import annotations

import re
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from structlog.contextvars import bind_contextvars, clear_contextvars

REQUEST_ID_SCOPE_KEY = "request_id"
_BASE_HTTP_REQUEST_ID_HEADER = "x-request-id"

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _request_id_from(headers: Headers) -> str:
    """沿用合法的客户端标识，否则生成 UUID；非法值绝不写进日志。"""

    candidate = headers.get(_BASE_HTTP_REQUEST_ID_HEADER)
    if isinstance(candidate, str) and _REQUEST_ID_RE.fullmatch(candidate):
        return candidate
    return str(uuid4())


class RequestContextMiddleware:
    """为每个 HTTP 请求净化/生成关联标识，绑定上下文并在响应头回传（纯 ASGI）。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _request_id_from(Headers(scope=scope))
        bind_contextvars(request_id=request_id)
        # 把同一个 id 存进 scope，供最外层 500 handler 读取：
        # 本中间件在 finally 里 clear_contextvars()，早于 ServerErrorMiddleware
        # 触发 Exception handler，届时 contextvar 已空。
        scope.setdefault("state", {})[REQUEST_ID_SCOPE_KEY] = request_id

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers[_BASE_HTTP_REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            clear_contextvars()
