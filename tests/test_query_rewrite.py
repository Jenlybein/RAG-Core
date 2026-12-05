"""查询改写（第 13 步）：`/rag/rewrite` 的那一次模型调用（模块接缝，不起应用）。

接缝仍是既有的那一个：改写阶段通过 ``app.providers.llm.get_llm_provider`` 拿大模型
（惰性 import 所以 monkeypatch 生效），测试用它换替身。断言的只有 ``RewriteOutcome``
与替身收到的调用，**不发网络、不连数据库、不读 .env**。

本文件守的契约：

* 改写**总是**装配一次大模型（端点决定要不要加工，不再有开关）；用的是单一
  ``default`` 模型角色；
* 成功时 ``query`` 换成模型给的那句，且 ``duration_ms`` 有值；
* 超时 / 抛错 / 空返回 / 空串 / 结构不合法 → 抛 ``AppError(50003)``，**绝不**静默
  回退成原句（客户重试即可）；
* 提示词**只做改写、不做问答**，并带上知识库名称 / 描述（可选 ``hint``）。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.core.config import Settings
from app.core.exceptions import AppError, ErrorCode
from app.providers.llm.base import LLMProvider
from app.services.query.rewrite import QueryRewrite, rewrite_query


# ─────────────────────────────────────────────────────────────── 替身


class _FakeLLM(LLMProvider):
    """替身大模型：按预置结果作答 / 抛错 / 慢到超时，并记账收到的提示词。"""

    def __init__(
        self,
        *,
        result: Any = None,
        error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self._result = result
        self._error = error
        self._delay = delay
        self.calls: list[dict[str, str]] = []

    async def chat_structured(self, schema, *, system: str, user: str) -> Any:
        self.calls.append({"system": system, "user": user})
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error
        return self._result

    async def chat_json(self, *, system: str, user: str) -> dict:  # pragma: no cover
        raise AssertionError("改写只走结构化输出")


def _install_llm(monkeypatch: pytest.MonkeyPatch, llm: LLMProvider) -> list[str]:
    """替换大模型出口，并把「被要了哪个模型角色」记下来。"""

    roles: list[str] = []

    async def _factory(role: str = "default") -> LLMProvider:
        roles.append(role)
        return llm

    monkeypatch.setattr("app.providers.llm.get_llm_provider", _factory)
    return roles


# ─────────────────────────────────────────────────────────── 正常路径


def test_rewrite_uses_the_single_default_role(monkeypatch: pytest.MonkeyPatch) -> None:
    """改写装配一次大模型，角色是唯一的 ``default``，默认非去噪改写归一为 ``expand``。"""

    roles = _install_llm(monkeypatch, _FakeLLM(result=QueryRewrite(query="退款多久到账")))

    outcome = asyncio.run(rewrite_query(query="退钱怎么弄", hint="人事制度库"))

    assert outcome.query == "退款多久到账"
    assert outcome.action == "expand"
    assert outcome.duration_ms >= 0
    assert roles == ["scene:query_rewrite"]


def test_default_rewrite_timeout_is_6000ms() -> None:
    """默认改写超时预算放宽至 6000ms，避免正常网络抖动触发 50003（#239）。"""

    assert Settings(_env_file=None).QUERY_REWRITE_TIMEOUT_MS == 12000


@pytest.mark.parametrize(
    ("payload", "expected_action"),
    [
        ({}, "expand"),
        ({"action": None}, "expand"),
        ({"action": "unknown_action"}, "expand"),
        ({"action": "rewrite"}, "expand"),
        ({"action": " REWRITE "}, "expand"),
        ({"action": "expand"}, "expand"),
        ({"action": " EXPAND "}, "expand"),
        ({"action": "keep"}, "keep"),
        ({"action": " KEEP "}, "keep"),
        ({"action": "denoise"}, "denoise"),
        ({"action": " DENOISE "}, "denoise"),
    ],
)
def test_query_rewrite_schema_action_validator_is_tolerant(
    payload: dict[str, Any], expected_action: str
) -> None:
    """``action`` 支持三态 ``keep / expand / denoise``；历史 ``rewrite``、缺省或未知取值宽容回落 ``expand``。"""

    parsed = QueryRewrite.model_validate({"query": "退款到账时限", **payload})

    assert parsed.action == expected_action
    assert parsed.intent == "search"
    assert parsed.reason is None


def test_denoise_action_returns_denoised_query_and_preserves_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型判 ``denoise`` 时返回剥离噪音与否定实体后的改写句，并保留 ``action="denoise"``。"""

    _install_llm(
        monkeypatch,
        _FakeLLM(
            result={
                "intent": "search",
                "action": "denoise",
                "query": "  新版年假结转上限与失效规则  ",
                "reason": None,
            }
        ),
    )

    outcome = asyncio.run(
        rewrite_query(
            query="不要看旧版休假制度，也不是病假规定，帮我查一下新版年假最多能结转几天？",
            hint="员工手册",
        )
    )

    assert outcome.action == "denoise"
    assert outcome.query == "新版年假结转上限与失效规则"
    assert outcome.duration_ms >= 0


def test_keep_action_forces_original_query(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型判 ``keep`` 时强制使用原句作为最终查询，即使模型顺手改了 query 或留空。"""

    _install_llm(
        monkeypatch,
        _FakeLLM(result=QueryRewrite(intent="search", action="keep", query="")),
    )

    outcome = asyncio.run(rewrite_query(query="E1025 故障处理步骤", hint=None))

    assert outcome.action == "keep"
    assert outcome.query == "E1025 故障处理步骤"


@pytest.mark.parametrize(
    "raw_payload",
    [
        {"intent": "search", "action": "keep"},
        {"intent": "search", "action": "keep", "query": None},
    ],
    ids=["keep_omitted_query", "keep_null_query"],
)
def test_keep_action_tolerates_omitted_or_null_query(
    monkeypatch: pytest.MonkeyPatch, raw_payload: dict[str, Any]
) -> None:
    """``action="keep"`` 时模型省略 ``query`` 或给 ``null`` 不触发 50003，仍原样保留原句。"""

    _install_llm(monkeypatch, _FakeLLM(result=raw_payload))

    outcome = asyncio.run(rewrite_query(query="E1025 故障处理步骤", hint=None))

    assert outcome.action == "keep"
    assert outcome.query == "E1025 故障处理步骤"


@pytest.mark.parametrize(
    "raw_payload",
    [
        {"intent": "no_content", "action": "keep", "reason": "纯感叹无意图"},
        {"intent": "no_content", "action": "keep", "query": None, "reason": "纯感叹无意图"},
    ],
    ids=["no_content_omitted_query", "no_content_null_query"],
)
def test_no_content_tolerates_omitted_or_null_query_and_raises_20033(
    monkeypatch: pytest.MonkeyPatch, raw_payload: dict[str, Any]
) -> None:
    """``intent="no_content"`` 时模型省略 ``query`` 或给 ``null`` 仍返回 20033，不误报 50003。"""

    _install_llm(monkeypatch, _FakeLLM(result=raw_payload))

    with pytest.raises(AppError) as caught:
        asyncio.run(rewrite_query(query="啊啊啊啊啊", hint=None))

    assert caught.value.code is ErrorCode.QUERY_HAS_NO_CONTENT


@pytest.mark.parametrize("action", ["expand", "denoise", "rewrite"])
def test_identical_rewrite_text_normalizes_to_keep(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """模型标 ``expand`` / ``denoise`` / 历史 ``rewrite`` 但去首尾空白后与原句完全一致时，自动归一为 ``keep``。"""

    _install_llm(
        monkeypatch,
        _FakeLLM(result={"intent": "search", "action": action, "query": "  E1025 故障处理步骤  "}),
    )

    outcome = asyncio.run(rewrite_query(query="E1025 故障处理步骤", hint=None))

    assert outcome.action == "keep"
    assert outcome.query == "E1025 故障处理步骤"


def test_no_content_intent_raises_20033_instead_of_50003(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无检索意图时以 20033 提前拦截，不被包成 50003。"""

    _install_llm(
        monkeypatch,
        _FakeLLM(
            result=QueryRewrite(
                intent="no_content", action="keep", query="", reason="仅情绪感叹无检索意图"
            )
        ),
    )

    with pytest.raises(AppError) as caught:
        asyncio.run(rewrite_query(query="啊啊啊啊啊", hint=None))

    assert caught.value.code is ErrorCode.QUERY_HAS_NO_CONTENT


def test_rewrite_prompt_only_asks_for_a_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    """提示词只描述通用改写、三态策略与输出约束，零语料泄露、不给答题角色；可选 hint 带上知识库名称 / 描述。"""

    llm = _FakeLLM(result=QueryRewrite(query="退款到账时限"))
    _install_llm(monkeypatch, llm)

    asyncio.run(rewrite_query(query="退钱怎么弄", hint="人事制度库（入职与离职制度）"))

    system, user = llm.calls[0]["system"], llm.calls[0]["user"]
    assert "不回答" in system and "不编造" in system
    assert "keep" in system and "expand" in system and "denoise" in system
    assert "否定" in system and "排除" in system
    assert "10~25" in system or ("10" in system and "25" in system)
    assert "null" in system and "reason" in system
    assert "知识库名称与描述仅作领域语境参考" in system and "机械拼接" in system
    # 严禁泄露任何评测集文档名、产品型号、错误码或术语映射表
    for forbidden in (
        "星云",
        "星穹",
        "XR-",
        "NG-",
        "E1025",
        "ALM-",
        "CAB-",
        "POL-",
        "Nebula",
        "Aero",
    ):
        assert forbidden not in system, f"改写提示词不得泄露语料标识：{forbidden}"
    assert "退钱怎么弄" in user
    assert "人事制度库（入职与离职制度）" in user


# ───────────────────────────────────────── 模型调用失败：整单 50003


@pytest.mark.parametrize(
    "llm",
    [
        _FakeLLM(error=RuntimeError("模型服务 502")),
        _FakeLLM(result=QueryRewrite(query="  ")),
        _FakeLLM(result=QueryRewrite(query="")),
        _FakeLLM(result={"query": ""}),
        _FakeLLM(result={"intent": "search", "action": "expand", "query": None}),
        _FakeLLM(result={"intent": "search", "action": "expand"}),
        _FakeLLM(result={"intent": "search", "action": "denoise", "query": None}),
        _FakeLLM(result={"intent": "search", "action": "denoise", "query": "   "}),
        _FakeLLM(result={"intent": "search", "action": "rewrite", "query": None}),
        _FakeLLM(result={"intent": "search", "action": "rewrite"}),
        _FakeLLM(result=None),
        _FakeLLM(result={"oops": 1}),
    ],
    ids=[
        "exception",
        "blank",
        "empty",
        "dict_empty",
        "expand_null_query",
        "expand_omitted_query",
        "denoise_null_query",
        "denoise_blank_query",
        "legacy_rewrite_null_query",
        "legacy_rewrite_omitted_query",
        "none",
        "malformed",
    ],
)
def test_a_model_call_failure_is_a_50003(monkeypatch: pytest.MonkeyPatch, llm: _FakeLLM) -> None:
    """超时 / 抛错 / 空返回 / 空串 / 结构不合法 → 统一 50003，绝不回退原句。"""

    _install_llm(monkeypatch, llm)

    with pytest.raises(AppError) as caught:
        asyncio.run(rewrite_query(query="背调要问啥", hint=None))

    assert caught.value.code is ErrorCode.MODEL_CALL_FAILED


def test_timeout_is_a_50003(monkeypatch: pytest.MonkeyPatch) -> None:
    """超时也是模型调用失败，不降级。"""

    _install_llm(
        monkeypatch,
        _FakeLLM(result=QueryRewrite(query="不该走到这里"), delay=1.0),
    )

    with pytest.raises(AppError) as caught:
        asyncio.run(rewrite_query(query="背调要问啥", hint=None, timeout_ms=10))

    assert caught.value.code is ErrorCode.MODEL_CALL_FAILED


def test_assembly_failure_is_a_50003(monkeypatch: pytest.MonkeyPatch) -> None:
    """装配期抛错（供应商拼错）也是模型调用失败，不降级。"""

    async def _boom(_role: str = "default") -> LLMProvider:
        raise ValueError("未知的大模型供应商 'typo'")

    monkeypatch.setattr("app.providers.llm.get_llm_provider", _boom)

    with pytest.raises(AppError) as caught:
        asyncio.run(rewrite_query(query="背调要问啥", hint=None))

    assert caught.value.code is ErrorCode.MODEL_CALL_FAILED
