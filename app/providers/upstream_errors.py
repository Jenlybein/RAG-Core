"""上游模型供应商错误统一分类、脱敏归因与致命错判定（Ticket #265）。

本模块属于 ``app.providers`` 最内层，**严禁 import ``app.services``**。
职责：
1. 将 LLM / Embedding / Rerank 三类 Provider 捕获的任意上游异常归一为脱敏的结构化归因
   :class:`UpstreamErrorInfo`（``provider`` / ``capability`` / ``status_code`` /
   ``upstream_code`` / ``retryable`` / ``category``）；
2. 明确区分**不可重试的上游账务/鉴权致命错**（401 / 402 / 403 及 ``AccountOverdueError`` /
   ``Arrearage`` / ``InsufficientBalance`` / ``InvalidApiKey`` / ``AuthenticationError`` /
   ``PermissionDeniedError`` 等）与**可重试瞬态错**（超时、429 限流、5xx 服务端错、网络连接异常）；
3. 严守日志与对外错误消息卫生：绝不把原始上游报错正文、API Key、用户原问句或切片内容写进
   ``upstream_code``、``AppError.data`` 或对外提示文案。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal
from urllib.parse import urlsplit

import httpx

from app.core.exceptions import AppError

UpstreamCapability = Literal["llm", "embedding", "rerank"]

CAPABILITY_LLM: Final[UpstreamCapability] = "llm"
CAPABILITY_EMBEDDING: Final[UpstreamCapability] = "embedding"
CAPABILITY_RERANK: Final[UpstreamCapability] = "rerank"

#: 挂载在 ``AppError.data`` 中的脱敏上游归因键名。
UPSTREAM_DATA_KEY: Final[str] = "upstream"

_VALID_CAPABILITIES: Final[frozenset[str]] = frozenset(
    {CAPABILITY_LLM, CAPABILITY_EMBEDDING, CAPABILITY_RERANK}
)

# 上游错误码白名单格式：短标识符，拒绝任何包含空白或长文本的原始错误正文。
_SAFE_CODE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{1,63}$")

# 明显像密钥前缀的串一律拒收，防止上游把 Key 拼进错误码字段。
_SECRET_PREFIXES: Final[tuple[str, ...]] = ("sk-", "rc_live_", "rc_test_", "bearer", "token")

# 已知账务欠费 / 余额不足错误码（小写归一匹配 -> 规范输出名）。
_BILLING_CODE_CANONICAL: Final[dict[str, str]] = {
    "accountoverdueerror": "AccountOverdueError",
    "arrearage": "Arrearage",
    "insufficientbalance": "InsufficientBalance",
    "insufficient_balance": "InsufficientBalance",
    "insufficientquota": "InsufficientQuota",
    "insufficient_quota": "InsufficientQuota",
    "billinghardlimitreached": "BillingHardLimitReached",
    "billing_hard_limit_reached": "BillingHardLimitReached",
    "billing_not_active": "BillingNotActive",
    "billingnotactive": "BillingNotActive",
    "quotaexhausted": "QuotaExhausted",
    "quota_exhausted": "QuotaExhausted",
    "paymentrequired": "PaymentRequired",
    "payment_required": "PaymentRequired",
}

# 已知鉴权 / 权限致命错误码（小写归一匹配 -> 规范输出名）。
_AUTH_CODE_CANONICAL: Final[dict[str, str]] = {
    "invalidapikey": "InvalidApiKey",
    "invalid_api_key": "InvalidApiKey",
    "authenticationerror": "AuthenticationError",
    "authentication_error": "AuthenticationError",
    "invalidauthentication": "InvalidAuthentication",
    "invalid_authentication": "InvalidAuthentication",
    "unauthorized": "Unauthorized",
    "permissiondeniederror": "PermissionDeniedError",
    "permission_denied": "PermissionDeniedError",
    "permissiondenied": "PermissionDeniedError",
    "accessdenied": "AccessDenied",
    "access_denied": "AccessDenied",
    "forbidden": "Forbidden",
    "accountdisabled": "AccountDisabled",
    "accountsuspended": "AccountSuspended",
}

# 已知瞬态可重试错误码（小写归一匹配 -> 规范输出名）。
_RATE_LIMIT_CODE_CANONICAL: Final[dict[str, str]] = {
    "ratelimiterror": "RateLimitError",
    "rate_limit_exceeded": "RateLimitError",
    "throttling": "Throttling",
    "toomanyrequests": "TooManyRequests",
}

# 允许在异常文本中做安全精确关键字识别的规范代码（仅命中白名单，绝不回传原文）。
_KNOWN_TEXT_CODES: Final[tuple[tuple[str, str], ...]] = (
    ("accountoverdueerror", "AccountOverdueError"),
    ("arrearage", "Arrearage"),
    ("insufficientbalance", "InsufficientBalance"),
    ("insufficient_balance", "InsufficientBalance"),
    ("insufficient_quota", "InsufficientQuota"),
    ("insufficientquota", "InsufficientQuota"),
    ("invalidapikey", "InvalidApiKey"),
    ("invalid_api_key", "InvalidApiKey"),
    ("authenticationerror", "AuthenticationError"),
    ("permissiondeniederror", "PermissionDeniedError"),
    ("ratelimiterror", "RateLimitError"),
)

_GENERIC_PROVIDERS: Final[frozenset[str]] = frozenset(
    {"", "unknown", "langchain", "openai_compatible", "default"}
)


@dataclass(frozen=True, slots=True)
class UpstreamErrorInfo:
    """脱敏后的上游供应商错误归因上下文。"""

    provider: str
    capability: UpstreamCapability
    status_code: int | None
    upstream_code: str | None
    retryable: bool
    category: str

    @property
    def is_fatal(self) -> bool:
        """是否属于不可重试的上游账务/鉴权致命错误（应立即熔断评测并告警运维）。"""

        return (not self.retryable) and self.category in {"billing", "auth"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "capability": self.capability,
            "status_code": self.status_code,
            "upstream_code": self.upstream_code,
            "retryable": self.retryable,
            "category": self.category,
        }

    def log_fields(self) -> dict[str, Any]:
        """脱敏结构化日志字段（不含任何 Key、原问句或切片内容）。"""

        return {
            "provider": self.provider,
            "capability": self.capability,
            "status_code": self.status_code,
            "upstream_code": self.upstream_code,
            "retryable": self.retryable,
        }


def _provider_from_base_url(base_url: str | None) -> str | None:
    if not base_url or not isinstance(base_url, str):
        return None
    raw = base_url.strip().lower()
    if not raw:
        return None
    host = (urlsplit(raw).hostname or raw).lower()
    if "aliyuncs.com" in host or "dashscope" in host:
        return "dashscope"
    if "volces.com" in host or "volcengine" in host or host.startswith("ark."):
        return "ark"
    if "deepseek.com" in host:
        return "deepseek"
    if "openai.com" in host:
        return "openai"
    if "anthropic.com" in host:
        return "anthropic"
    if "googleapis.com" in host:
        return "gemini"
    return None


def infer_provider_name(
    *,
    provider: str | None = None,
    base_url: str | None = None,
) -> str:
    """根据显式供应商标识与端点 URL 归一出规范供应商名（如 ``ark`` / ``dashscope`` / ``qwen3``）。"""

    normalized = provider.strip().lower() if isinstance(provider, str) else ""
    url_vendor = _provider_from_base_url(base_url)

    # qwen / qwen3 指向阿里百炼（aliyuncs / dashscope）时明确归因为 dashscope，
    # 便于运维在账务告警中一眼区分火山方舟 ark 与阿里百炼 dashscope。
    if normalized in {"qwen", "qwen3"} and url_vendor is not None:
        return url_vendor

    if normalized and normalized not in _GENERIC_PROVIDERS:
        return normalized
    if url_vendor is not None:
        return url_vendor
    return "unknown"


def _sanitize_code(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    token = raw.strip()
    if not token or not _SAFE_CODE_RE.match(token):
        return None
    lower = token.lower()
    if any(lower.startswith(prefix) for prefix in _SECRET_PREFIXES):
        return None
    if lower in _BILLING_CODE_CANONICAL:
        return _BILLING_CODE_CANONICAL[lower]
    if lower in _AUTH_CODE_CANONICAL:
        return _AUTH_CODE_CANONICAL[lower]
    if lower in _RATE_LIMIT_CODE_CANONICAL:
        return _RATE_LIMIT_CODE_CANONICAL[lower]
    return token


def _extract_payload_code(payload: Any) -> str | None:
    if isinstance(payload, Mapping):
        err = payload.get("error")
        if isinstance(err, Mapping):
            for key in ("code", "type"):
                code = _sanitize_code(err.get(key))
                if code is not None:
                    return code
        for key in ("code", "error_code", "type"):
            code = _sanitize_code(payload.get(key))
            if code is not None:
                return code
    return None


def _extract_response_status_and_code(response: Any) -> tuple[int | None, str | None]:
    status_code: int | None = None
    upstream_code: str | None = None

    raw_status = getattr(response, "status_code", None)
    if isinstance(raw_status, int) and not isinstance(raw_status, bool):
        status_code = raw_status

    json_fn = getattr(response, "json", None)
    if callable(json_fn):
        try:
            payload = json_fn()
            upstream_code = _extract_payload_code(payload)
        except Exception:  # noqa: BLE001 - 非 JSON 响应直接跳过解析
            upstream_code = None

    if upstream_code is None:
        raw_text = getattr(response, "text", None)
        if isinstance(raw_text, str) and raw_text.strip().startswith("{"):
            try:
                upstream_code = _extract_payload_code(json.loads(raw_text))
            except Exception:  # noqa: BLE001
                upstream_code = None

    return status_code, upstream_code


def _extract_known_code_from_text(exc: BaseException) -> str | None:
    text = str(exc).lower()
    if not text:
        return None
    for needle, canonical in _KNOWN_TEXT_CODES:
        if needle in text:
            return canonical
    return None


def _iter_exception_chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen and len(chain) < 6:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__
    return chain


def _safe_request_url(obj: Any) -> str | None:
    try:
        req = getattr(obj, "request", None)
    except RuntimeError:
        return None
    req_url = getattr(req, "url", None)
    return str(req_url) if req_url is not None else None


def _is_timeout_exception(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return True
    name = type(exc).__name__.lower()
    return "timeout" in name


def _is_network_exception(exc: BaseException) -> bool:
    if isinstance(exc, (ConnectionError, httpx.RequestError)):
        return True
    name = type(exc).__name__.lower()
    return "connection" in name or "network" in name


def _classify_category_and_retryable(
    *,
    status_code: int | None,
    upstream_code: str | None,
    chain: list[BaseException],
) -> tuple[str, bool, str | None]:
    lower_code = upstream_code.lower() if upstream_code else ""
    class_names = {type(item).__name__ for item in chain}

    # 1. 账务欠费 / 余额不足（最高优先级：402 或明确欠费码，哪怕 HTTP 状态是 403/400/429）
    if lower_code in _BILLING_CODE_CANONICAL or status_code == 402:
        code = upstream_code or ("PaymentRequired" if status_code == 402 else None)
        return "billing", False, code

    # 2. 鉴权 / 权限拒绝（401 / 403 或明确鉴权码/异常类）
    if (
        status_code in {401, 403}
        or lower_code in _AUTH_CODE_CANONICAL
        or bool(class_names & {"AuthenticationError", "PermissionDeniedError"})
    ):
        fallback_code = upstream_code
        if fallback_code is None:
            if status_code == 401 or "AuthenticationError" in class_names:
                fallback_code = "AuthenticationError"
            else:
                fallback_code = "PermissionDeniedError"
        return "auth", False, fallback_code

    # 3. 限流（429）
    if (
        status_code == 429
        or lower_code in _RATE_LIMIT_CODE_CANONICAL
        or "RateLimitError" in class_names
    ):
        return "rate_limit", True, upstream_code or "RateLimitError"

    # 4. 超时（TimeoutError / httpx.TimeoutException / 408 / 504）
    if status_code in {408, 504} or any(_is_timeout_exception(item) for item in chain):
        return "timeout", True, upstream_code or "Timeout"

    # 5. 上游 5xx 服务端异常
    if status_code is not None and 500 <= status_code < 600:
        return "server_error", True, upstream_code or f"HTTP_{status_code}"

    # 6. 网络连接中断
    if any(_is_network_exception(item) for item in chain):
        return "network", True, upstream_code or "ConnectionError"

    # 7. 其余 4xx 客户端错误（非账务/非鉴权，如 400/404/422）
    if status_code is not None and 400 <= status_code < 500:
        return "client_error", False, upstream_code or f"HTTP_{status_code}"

    return "unknown", True, upstream_code


def classify_upstream_error(
    exc: BaseException,
    *,
    provider: str | None = None,
    capability: UpstreamCapability,
    base_url: str | None = None,
) -> UpstreamErrorInfo:
    """将上游 Provider 异常归一为脱敏结构化归因信息。"""

    # 若异常本身已携带上游归因（例如 LLMRerankProvider 捕获 LangChainLLMProvider 抛出的 AppError），
    # 沿用其底层供应商与错误码，同时按当前能力位归属。
    existing = extract_upstream_error(exc)
    if existing is not None:
        resolved_provider = (
            existing.provider
            if existing.provider not in _GENERIC_PROVIDERS
            else infer_provider_name(provider=provider, base_url=base_url)
        )
        return UpstreamErrorInfo(
            provider=resolved_provider,
            capability=capability,
            status_code=existing.status_code,
            upstream_code=existing.upstream_code,
            retryable=existing.retryable,
            category=existing.category,
        )

    chain = _iter_exception_chain(exc)
    status_code: int | None = None
    upstream_code: str | None = None
    inferred_url: str | None = base_url

    for item in chain:
        if status_code is None:
            raw_status = getattr(item, "status_code", None)
            if isinstance(raw_status, int) and not isinstance(raw_status, bool):
                status_code = raw_status

        if upstream_code is None:
            body = getattr(item, "body", None)
            upstream_code = _extract_payload_code(body)
        if upstream_code is None:
            upstream_code = _sanitize_code(getattr(item, "upstream_code", None))
        if upstream_code is None:
            upstream_code = _sanitize_code(getattr(item, "code", None))

        response = getattr(item, "response", None)
        if response is not None:
            resp_status, resp_code = _extract_response_status_and_code(response)
            if status_code is None and resp_status is not None:
                status_code = resp_status
            if upstream_code is None and resp_code is not None:
                upstream_code = resp_code
            if not inferred_url:
                inferred_url = _safe_request_url(response)

        if not inferred_url:
            inferred_url = _safe_request_url(item)

    if upstream_code is None:
        for item in chain:
            found = _extract_known_code_from_text(item)
            if found is not None:
                upstream_code = found
                break

    category, retryable, resolved_code = _classify_category_and_retryable(
        status_code=status_code,
        upstream_code=upstream_code,
        chain=chain,
    )
    resolved_provider = infer_provider_name(provider=provider, base_url=inferred_url)
    return UpstreamErrorInfo(
        provider=resolved_provider,
        capability=capability,
        status_code=status_code,
        upstream_code=resolved_code,
        retryable=retryable,
        category=category,
    )


def upstream_error_data(info: UpstreamErrorInfo) -> dict[str, Any]:
    """构造挂载到 ``AppError.data`` 的规范脱敏字典。"""

    return {UPSTREAM_DATA_KEY: info.to_dict()}


def extract_upstream_error(
    exc: BaseException | Mapping[str, Any] | None,
) -> UpstreamErrorInfo | None:
    """从 ``AppError``（或其 ``__cause__`` 链、或原始字典）中提取结构化上游归因。"""

    if exc is None:
        return None
    if isinstance(exc, UpstreamErrorInfo):
        return exc

    raw_upstream: Mapping[str, Any] | None = None
    if isinstance(exc, Mapping):
        candidate = exc.get(UPSTREAM_DATA_KEY)
        raw_upstream = candidate if isinstance(candidate, Mapping) else exc
    elif isinstance(exc, BaseException):
        for item in _iter_exception_chain(exc):
            if isinstance(item, AppError) and isinstance(item.data, Mapping):
                candidate = item.data.get(UPSTREAM_DATA_KEY)
                if isinstance(candidate, Mapping):
                    raw_upstream = candidate
                    break

    if not isinstance(raw_upstream, Mapping):
        return None

    raw_cap = str(raw_upstream.get("capability") or "").strip().lower()
    if raw_cap not in _VALID_CAPABILITIES:
        return None

    raw_provider = str(raw_upstream.get("provider") or "unknown").strip().lower() or "unknown"
    raw_status = raw_upstream.get("status_code")
    status_code = (
        raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else None
    )
    upstream_code = _sanitize_code(raw_upstream.get("upstream_code"))
    raw_retryable = raw_upstream.get("retryable")

    raw_category = raw_upstream.get("category")
    if isinstance(raw_category, str) and raw_category.strip():
        category = raw_category.strip().lower()
        retryable = (
            bool(raw_retryable)
            if isinstance(raw_retryable, bool)
            else (category not in {"billing", "auth", "client_error"})
        )
    else:
        category, inferred_retryable, upstream_code = _classify_category_and_retryable(
            status_code=status_code,
            upstream_code=upstream_code,
            chain=[],
        )
        retryable = raw_retryable if isinstance(raw_retryable, bool) else inferred_retryable

    return UpstreamErrorInfo(
        provider=raw_provider,
        capability=raw_cap,  # type: ignore[arg-type]
        status_code=status_code,
        upstream_code=upstream_code,
        retryable=retryable,
        category=category,
    )


def is_fatal_upstream_error(
    exc: BaseException | UpstreamErrorInfo | Mapping[str, Any] | None,
) -> bool:
    """判断异常或归因对象是否属于不可重试的上游账务/鉴权致命错。"""

    info = exc if isinstance(exc, UpstreamErrorInfo) else extract_upstream_error(exc)
    return info is not None and info.is_fatal


def format_sanitized_upstream_message(info: UpstreamErrorInfo) -> str:
    """构造完全脱敏的上游失败摘要文案（绝不拼接原始异常文本、Key、查询或切片正文）。"""

    parts = [f"provider={info.provider}", f"capability={info.capability}"]
    if info.status_code is not None:
        parts.append(f"status={info.status_code}")
    if info.upstream_code:
        parts.append(f"code={info.upstream_code}")
    parts.append(f"retryable={str(info.retryable).lower()}")
    return f"上游模型调用失败（{', '.join(parts)}）"


__all__ = [
    "CAPABILITY_EMBEDDING",
    "CAPABILITY_LLM",
    "CAPABILITY_RERANK",
    "UPSTREAM_DATA_KEY",
    "UpstreamCapability",
    "UpstreamErrorInfo",
    "classify_upstream_error",
    "extract_upstream_error",
    "format_sanitized_upstream_message",
    "infer_provider_name",
    "is_fatal_upstream_error",
    "upstream_error_data",
]
