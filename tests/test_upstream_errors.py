"""上游模型供应商错误归因与脱敏分类器单元测试（Ticket #265）。

接缝：``app.providers.upstream_errors`` 的公开分类、提取与脱敏辅助接口。
全部离线，不发真实网络请求。
"""

from __future__ import annotations

import httpx
import openai
import pytest

from app.core.exceptions import AppError, ErrorCode
from app.providers.upstream_errors import (
    CAPABILITY_EMBEDDING,
    CAPABILITY_LLM,
    CAPABILITY_RERANK,
    classify_upstream_error,
    extract_upstream_error,
    format_sanitized_upstream_message,
    infer_provider_name,
    is_fatal_upstream_error,
    upstream_error_data,
)


def _http_status_error(
    status_code: int,
    payload: dict[str, object],
    *,
    url: str = "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", url)
    response = httpx.Response(status_code, json=payload, request=request)
    return httpx.HTTPStatusError("upstream error", request=request, response=response)


def _openai_status_error(
    exc_cls: type[openai.APIStatusError],
    status_code: int,
    body: dict[str, object],
    *,
    url: str = "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
    message: str = "upstream failure",
) -> openai.APIStatusError:
    request = httpx.Request("POST", url)
    response = httpx.Response(status_code, json=body, request=request)
    return exc_cls(message=message, response=response, body=body)


@pytest.mark.parametrize(
    ("provider", "base_url", "expected"),
    [
        ("ark", "https://ark.cn-beijing.volces.com/api/v3", "ark"),
        ("ark", "", "ark"),
        ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "dashscope"),
        ("qwen", "https://ws-12345.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "dashscope"),
        ("qwen3", "https://ws-12345.cn-beijing.maas.aliyuncs.com/compatible-api/v1", "dashscope"),
        ("qwen3", "https://rerank.example.test/compatible-api/v1", "qwen3"),
        (None, "https://ws-12345.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "dashscope"),
        (None, "https://ark.cn-beijing.volces.com/api/v3", "ark"),
        (None, "https://api.openai.com/v1", "openai"),
        (None, "https://api.deepseek.com/v1", "deepseek"),
        ("openai", "", "openai"),
        ("deepseek", "", "deepseek"),
        (None, "", "unknown"),
    ],
)
def test_infer_provider_name_distinguishes_ark_dashscope_and_other_vendors(
    provider: str | None,
    base_url: str,
    expected: str,
) -> None:
    assert infer_provider_name(provider=provider, base_url=base_url) == expected


def test_ark_403_account_overdue_is_classified_as_non_retryable_billing_fatal() -> None:
    exc = _openai_status_error(
        openai.PermissionDeniedError,
        403,
        {
            "error": {
                "code": "AccountOverdueError",
                "message": "Your account has an overdue balance. key=sk-secret-ark query=退款政策",
                "type": "Forbidden",
            }
        },
        message="Error code: 403 - AccountOverdueError sk-secret-ark",
    )

    info = classify_upstream_error(
        exc,
        provider="ark",
        capability=CAPABILITY_LLM,
        base_url="https://ark.cn-beijing.volces.com/api/v3",
    )

    assert info.provider == "ark"
    assert info.capability == "llm"
    assert info.status_code == 403
    assert info.upstream_code == "AccountOverdueError"
    assert info.retryable is False
    assert info.category == "billing"
    assert info.is_fatal is True

    sanitized_msg = format_sanitized_upstream_message(info)
    assert "sk-secret-ark" not in sanitized_msg
    assert "退款政策" not in sanitized_msg
    assert "ark" in sanitized_msg
    assert "AccountOverdueError" in sanitized_msg


@pytest.mark.parametrize(
    ("status_code", "payload", "expected_code", "expected_category"),
    [
        (403, {"code": "Arrearage", "message": "Account in arrears"}, "Arrearage", "billing"),
        (
            402,
            {"error": {"code": "InsufficientBalance", "message": "no money"}},
            "InsufficientBalance",
            "billing",
        ),
        (
            401,
            {"error": {"code": "InvalidApiKey", "message": "bad key sk-123"}},
            "InvalidApiKey",
            "auth",
        ),
        (
            401,
            {"error": {"code": "AuthenticationError", "message": "unauth"}},
            "AuthenticationError",
            "auth",
        ),
        (
            403,
            {"error": {"code": "PermissionDeniedError", "message": "denied"}},
            "PermissionDeniedError",
            "auth",
        ),
    ],
)
def test_billing_and_auth_errors_are_non_retryable_and_fatal(
    status_code: int,
    payload: dict[str, object],
    expected_code: str,
    expected_category: str,
) -> None:
    exc = _http_status_error(
        status_code,
        payload,
        url="https://ws-abc.cn-beijing.maas.aliyuncs.com/compatible-api/v1/reranks",
    )

    info = classify_upstream_error(
        exc,
        provider="qwen3",
        capability=CAPABILITY_RERANK,
        base_url="https://ws-abc.cn-beijing.maas.aliyuncs.com/compatible-api/v1",
    )

    assert info.provider == "dashscope"
    assert info.capability == "rerank"
    assert info.status_code == status_code
    assert info.upstream_code == expected_code
    assert info.retryable is False
    assert info.category == expected_category
    assert info.is_fatal is True


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_category"),
    [
        (TimeoutError("timed out"), None, "timeout"),
        (
            httpx.ReadTimeout("read timed out"),
            None,
            "timeout",
        ),
        (
            httpx.ConnectError("connection reset"),
            None,
            "network",
        ),
        (
            _http_status_error(429, {"error": {"code": "RateLimitError", "message": "slow down"}}),
            429,
            "rate_limit",
        ),
        (
            _http_status_error(503, {"error": {"code": "ServiceUnavailable", "message": "busy"}}),
            503,
            "server_error",
        ),
        (
            _http_status_error(500, {"message": "internal server error"}),
            500,
            "server_error",
        ),
    ],
)
def test_transient_errors_are_retryable_and_not_fatal(
    exc: Exception,
    expected_status: int | None,
    expected_category: str,
) -> None:
    info = classify_upstream_error(
        exc,
        provider="dashscope",
        capability=CAPABILITY_EMBEDDING,
    )

    assert info.provider == "dashscope"
    assert info.capability == "embedding"
    assert info.status_code == expected_status
    assert info.retryable is True
    assert info.category == expected_category
    assert info.is_fatal is False


def test_sanitization_rejects_raw_prose_or_secrets_in_upstream_code() -> None:
    exc = _http_status_error(
        403,
        {
            "error": {
                "code": "Bearer sk-live-secret-key-999 query=用户机密问句 chunk=切片正文内容",
                "message": "forbidden",
            }
        },
    )

    info = classify_upstream_error(exc, provider="ark", capability=CAPABILITY_LLM)

    assert info.retryable is False
    assert info.is_fatal is True
    assert info.upstream_code is None or (
        "sk-live-secret-key-999" not in info.upstream_code
        and "用户机密问句" not in info.upstream_code
        and "切片正文内容" not in info.upstream_code
    )
    serialized = str(info.to_dict())
    assert "sk-live-secret-key-999" not in serialized
    assert "用户机密问句" not in serialized
    assert "切片正文内容" not in serialized


def test_extract_and_is_fatal_work_with_app_error_data_even_without_category() -> None:
    err = AppError(
        ErrorCode.MODEL_CALL_FAILED,
        data={
            "upstream": {
                "provider": "ark",
                "capability": "llm",
                "status_code": 403,
                "upstream_code": "AccountOverdueError",
                "retryable": False,
            }
        },
    )

    extracted = extract_upstream_error(err)
    assert extracted is not None
    assert extracted.provider == "ark"
    assert extracted.capability == "llm"
    assert extracted.status_code == 403
    assert extracted.upstream_code == "AccountOverdueError"
    assert extracted.retryable is False
    assert is_fatal_upstream_error(err) is True

    retryable_err = AppError(
        ErrorCode.MODEL_CALL_FAILED,
        data=upstream_error_data(
            classify_upstream_error(
                TimeoutError("slow"),
                provider="ark",
                capability=CAPABILITY_LLM,
            )
        ),
    )
    assert is_fatal_upstream_error(retryable_err) is False


# ─────────────────────────── 编排层（改写 / 分解 / Research）归因透传与日志卫生


@pytest.mark.asyncio
async def test_rewrite_decompose_and_research_preserve_upstream_attribution_and_log_hygiene(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """改写、分解与 Research 抛 50003 时必须保留底层供应商归因，且日志零敏感信息泄露。"""

    import structlog

    from app.services.query import decompose as decompose_mod
    from app.services.query import rewrite as rewrite_mod
    from app.services.research import ResearchPlan, run_research

    secret_key = "sk-orch-secret-999"
    secret_query = "机密业务提问-ORCH-SENTINEL"
    secret_chunk = "机密切片正文-ORCH-CHUNK-SENTINEL"

    ark_billing_err = AppError(
        ErrorCode.LLM_FAILED,
        format_sanitized_upstream_message(
            classify_upstream_error(
                _openai_status_error(
                    openai.PermissionDeniedError,
                    403,
                    {
                        "error": {
                            "code": "AccountOverdueError",
                            "message": f"overdue {secret_key} {secret_query} {secret_chunk}",
                        }
                    },
                ),
                provider="ark",
                capability=CAPABILITY_LLM,
            )
        ),
        data=upstream_error_data(
            classify_upstream_error(
                _openai_status_error(
                    openai.PermissionDeniedError,
                    403,
                    {
                        "error": {
                            "code": "AccountOverdueError",
                            "message": f"overdue {secret_key} {secret_query} {secret_chunk}",
                        }
                    },
                ),
                provider="ark",
                capability=CAPABILITY_LLM,
            )
        ),
    )

    class _FailingLLM:
        async def chat_structured(self, *_args: object, **_kwargs: object) -> object:
            raise ark_billing_err

    async def _failing_factory(*_args: object, **_kwargs: object) -> _FailingLLM:
        return _FailingLLM()

    monkeypatch.setattr("app.providers.llm.get_llm_provider", _failing_factory)

    with structlog.testing.capture_logs() as captured:
        # 1) rewrite
        with pytest.raises(AppError) as rw_exc:
            await rewrite_mod.rewrite_query(query=secret_query)
        assert rw_exc.value.code == ErrorCode.MODEL_CALL_FAILED
        assert rw_exc.value.data["upstream"]["provider"] == "ark"
        assert rw_exc.value.data["upstream"]["capability"] == "llm"
        assert rw_exc.value.data["upstream"]["status_code"] == 403
        assert rw_exc.value.data["upstream"]["upstream_code"] == "AccountOverdueError"
        assert rw_exc.value.data["upstream"]["retryable"] is False

        # 2) decompose
        with pytest.raises(AppError) as dc_exc:
            await decompose_mod.plan_decompose(query=secret_query, llm_factory=_failing_factory)
        assert dc_exc.value.code == ErrorCode.MODEL_CALL_FAILED
        assert dc_exc.value.data["upstream"]["provider"] == "ark"
        assert dc_exc.value.data["upstream"]["upstream_code"] == "AccountOverdueError"
        assert dc_exc.value.data["upstream"]["retryable"] is False

        # 3) research (plan stage)
        async def _fake_search(_sub_query: str) -> list[dict[str, object]]:
            return [{"section_id": "s1", "chunk_id": "c1", "content": secret_chunk}]

        with pytest.raises(AppError) as rs_plan_exc:
            await run_research(
                query=secret_query,
                tenant_id="tenant-test",
                search=_fake_search,
                llm_factory=_failing_factory,
            )
        assert rs_plan_exc.value.code == ErrorCode.MODEL_CALL_FAILED
        assert rs_plan_exc.value.data["upstream"]["provider"] == "ark"
        assert rs_plan_exc.value.data["upstream"]["upstream_code"] == "AccountOverdueError"
        assert rs_plan_exc.value.data["upstream"]["retryable"] is False

        # 4) research (judge stage) & (finalize stage)
        class _StageFailLLM:
            def __init__(self, fail_on_call: int) -> None:
                self._fail_on_call = fail_on_call
                self._calls = 0

            async def chat_structured(self, *_args: object, **_kwargs: object) -> object:
                self._calls += 1
                if self._calls == self._fail_on_call:
                    raise ark_billing_err
                if self._calls == 1:
                    return ResearchPlan(
                        points=["核对参数"],
                        queries=[{"point": 1, "query": "核对参数"}],
                    )
                return {
                    "points": [{"point": 1, "status": "supported", "materials": [1]}],
                    "queries": [],
                }

        for fail_call in (2, 3):
            llm_stub = _StageFailLLM(fail_on_call=fail_call)

            async def _factory(stub: _StageFailLLM = llm_stub) -> _StageFailLLM:
                return stub

            with pytest.raises(AppError) as rs_exc:
                await run_research(
                    query=secret_query,
                    tenant_id="tenant-test",
                    search=_fake_search,
                    llm_factory=_factory,
                )
            assert rs_exc.value.code == ErrorCode.MODEL_CALL_FAILED
            assert rs_exc.value.data["upstream"]["provider"] == "ark"
            assert rs_exc.value.data["upstream"]["upstream_code"] == "AccountOverdueError"
            assert rs_exc.value.data["upstream"]["retryable"] is False

    # 验证日志记录了脱敏的归因字段且绝无敏感内容泄露
    warning_logs = [entry for entry in captured if entry.get("log_level") == "warning"]
    assert len(warning_logs) >= 5
    for entry in warning_logs:
        assert entry.get("provider") == "ark"
        assert entry.get("capability") == "llm"
        assert entry.get("upstream_code") == "AccountOverdueError"
        assert entry.get("retryable") is False
    logs_blob = str(captured)
    for secret in (secret_key, secret_query, secret_chunk):
        assert secret not in logs_blob


def test_http_200_error_handler_and_mcp_translation_stay_backward_compatible() -> None:
    """带脱敏 upstream 归因的 50003 仍保持 HTTP 200 业务码与 MCP ``code|msg`` 契约兼容。"""

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.error_handlers import install_handlers

    err = AppError(
        ErrorCode.MODEL_CALL_FAILED,
        data={
            "upstream": {
                "provider": "ark",
                "capability": "llm",
                "status_code": 403,
                "upstream_code": "AccountOverdueError",
                "retryable": False,
                "category": "billing",
            }
        },
    )

    test_app = FastAPI()

    @test_app.get("/model-fail")
    async def _fail() -> None:
        raise err

    install_handlers(test_app)
    with TestClient(test_app) as client:
        resp = client.get("/model-fail")

    assert resp.status_code == 200
    assert resp.json() == {
        "code": 50003,
        "msg": "model call failed",
        "data": {
            "upstream": {
                "provider": "ark",
                "capability": "llm",
                "status_code": 403,
                "upstream_code": "AccountOverdueError",
                "retryable": False,
                "category": "billing",
            }
        },
    }
    # MCP 侧沿用 f"{exc.code.value}|{exc.msg}" 契约
    assert f"{err.code.value}|{err.msg}" == "50003|model call failed"
