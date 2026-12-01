"""#246 独立极简查询分解器与超时配置单元测试（纯函数 / Provider 工厂接缝）。

覆盖：
- ``Settings.DECOMPOSE_TIMEOUT_MS`` 默认值 8000 与边界校验 ``[1000, 60000]``；
- ``DecomposePlan`` 宽容回落（未知/缺失 ``intent`` -> ``search``，未知/缺失 ``action`` -> ``direct``，
  ``sub_queries=None`` -> ``[]``）；
- ``plan_decompose`` 行为：``direct`` 快路径、``decompose`` 正交拆解、空白规范化/去空/保序去重/截断、
  收敛后 ``<= 1`` 条自动折叠为 ``direct``；
- 意图判定先于计划校验：``no_content`` -> ``20033``，超时/模型异常/非法结构 -> ``50003``；
- 系统提示词反语料泄露守卫与中性 ``kb_context`` 透传。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import AppError, ErrorCode
from app.services.query.decompose import (
    ACTION_DECOMPOSE,
    ACTION_DIRECT,
    DecomposePlan,
    _SYSTEM_PROMPT,
    plan_decompose,
)


class _StubLLM:
    """只实现 ``chat_structured`` 的最小模型替身。"""

    def __init__(
        self, reply: Any = None, *, exc: Exception | None = None, delay_s: float = 0.0
    ) -> None:
        self._reply = reply
        self._exc = exc
        self._delay_s = delay_s
        self.calls: list[dict[str, Any]] = []

    async def chat_structured(self, schema: Any, *, system: str, user: str) -> Any:
        self.calls.append({"schema": schema, "system": system, "user": user})
        if self._delay_s > 0:
            await asyncio.sleep(self._delay_s)
        if self._exc is not None:
            raise self._exc
        return self._reply


def _factory(llm: _StubLLM):
    async def _get() -> _StubLLM:
        return llm

    return _get


# ──────────────────────────────────────────────── 配置边界


def test_decompose_timeout_ms_default_and_bounds() -> None:
    default_settings = Settings(_env_file=None)
    assert default_settings.DECOMPOSE_TIMEOUT_MS == 8000

    assert Settings(_env_file=None, DECOMPOSE_TIMEOUT_MS=1000).DECOMPOSE_TIMEOUT_MS == 1000
    assert Settings(_env_file=None, DECOMPOSE_TIMEOUT_MS=60000).DECOMPOSE_TIMEOUT_MS == 60000

    for bad in (999, 0, -100, 60001):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, DECOMPOSE_TIMEOUT_MS=bad)


# ──────────────────────────────────────────────── Schema 宽容校验


def test_decompose_plan_defaults_and_lenient_validators() -> None:
    plan = DecomposePlan.model_validate({})
    assert plan.intent == "search"
    assert plan.action == ACTION_DIRECT
    assert plan.sub_queries == []
    assert plan.rewritten_query is None
    assert plan.reason is None

    weird = DecomposePlan.model_validate(
        {"intent": "unknown-intent", "action": "split", "sub_queries": None, "reason": None}
    )
    assert weird.intent == "search"
    assert weird.action == ACTION_DIRECT
    assert weird.sub_queries == []
    assert weird.rewritten_query is None

    no_content = DecomposePlan.model_validate(
        {"intent": "no_content", "action": "direct", "sub_queries": [], "reason": "只有感叹词"}
    )
    assert no_content.intent == "no_content"
    assert no_content.reason == "只有感叹词"


# ──────────────────────────────────────────────── direct / decompose / 规范化与折叠


@pytest.mark.asyncio
async def test_plan_decompose_returns_direct_without_sub_queries() -> None:
    llm = _StubLLM(DecomposePlan(intent="search", action="direct", sub_queries=[], reason=None))

    outcome = await plan_decompose(
        query="错误码 E1025 怎么排查",
        max_sub_queries=4,
        kb_context="技术支持库（产品手册与排障指南）",
        llm_factory=_factory(llm),
    )

    assert outcome.action == ACTION_DIRECT
    assert outcome.sub_queries == ()
    assert outcome.duration_ms >= 0
    assert len(llm.calls) == 1
    assert llm.calls[0]["schema"] is DecomposePlan
    assert "错误码 E1025 怎么排查" in llm.calls[0]["user"]
    assert "技术支持库（产品手册与排障指南）" in llm.calls[0]["user"]
    assert "4" in llm.calls[0]["user"]


@pytest.mark.asyncio
async def test_plan_decompose_normalizes_dedups_and_truncates_sub_queries() -> None:
    llm = _StubLLM(
        {
            "intent": "search",
            "action": "decompose",
            "sub_queries": [
                "  A 产品   保修期限  ",
                "",
                "   ",
                "A 产品 保修期限",  # 空白归一化后重复，应去重
                "B 产品 保修期限",
                "C 产品 保修期限",
                "D 产品 保修期限",  # 超出 max_sub_queries=3，应截断
            ],
            "reason": None,
        }
    )

    outcome = await plan_decompose(
        query="对比 A、B、C、D 产品的保修期限",
        max_sub_queries=3,
        llm_factory=_factory(llm),
    )

    assert outcome.action == ACTION_DECOMPOSE
    assert outcome.sub_queries == (
        "A 产品 保修期限",
        "B 产品 保修期限",
        "C 产品 保修期限",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_sub_queries",
    [
        [],
        ["   ", ""],
        ["仅剩一条子查询"],
        ["重复子查询", "  重复子查询  "],
    ],
)
async def test_plan_decompose_folds_single_or_empty_sub_queries_back_to_direct(
    raw_sub_queries: list[str],
) -> None:
    llm = _StubLLM(
        {
            "intent": "search",
            "action": "decompose",
            "sub_queries": raw_sub_queries,
            "reason": None,
        }
    )

    outcome = await plan_decompose(
        query="退款流程是什么",
        max_sub_queries=4,
        llm_factory=_factory(llm),
    )

    assert outcome.action == ACTION_DIRECT
    assert outcome.sub_queries == ()


# ──────────────────────────────────────────────── 意图判定与错误处理


@pytest.mark.asyncio
async def test_plan_decompose_checks_no_content_before_plan_coercion() -> None:
    """即使模型在 ``no_content`` 时把 ``sub_queries`` 填成异常形状，仍必须返回 ``20033``。"""

    llm = _StubLLM({"intent": "no_content", "reason": "纯情绪发泄", "sub_queries": "invalid"})

    with pytest.raises(AppError) as caught:
        await plan_decompose(query="啊啊啊", llm_factory=_factory(llm))

    assert caught.value.code == ErrorCode.QUERY_HAS_NO_CONTENT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_intent",
    ["NO_CONTENT", " no_content ", "  No_Content\n"],
)
async def test_plan_decompose_rejects_case_and_whitespace_no_content_with_20033(
    raw_intent: str,
) -> None:
    """大小写或首尾空白包裹的 ``no_content`` 同样必须触发 ``20033``，不可被绕过。"""

    llm = _StubLLM({"intent": raw_intent, "reason": "无实质内容"})

    with pytest.raises(AppError) as caught:
        await plan_decompose(query="？？？", llm_factory=_factory(llm))

    assert caught.value.code == ErrorCode.QUERY_HAS_NO_CONTENT


@pytest.mark.asyncio
async def test_plan_decompose_timeout_raises_50003() -> None:
    llm = _StubLLM(
        DecomposePlan(intent="search", action="direct"),
        delay_s=0.2,
    )

    with pytest.raises(AppError) as caught:
        await plan_decompose(query="测试超时", timeout_ms=20, llm_factory=_factory(llm))

    assert caught.value.code == ErrorCode.MODEL_CALL_FAILED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm",
    [
        _StubLLM(exc=RuntimeError("upstream 502")),
        _StubLLM(reply="not-a-dict-or-model"),
        _StubLLM(reply={"intent": "search", "action": "decompose", "sub_queries": 12345}),
    ],
)
async def test_plan_decompose_provider_failure_or_malformed_output_raises_50003(
    llm: _StubLLM,
) -> None:
    with pytest.raises(AppError) as caught:
        await plan_decompose(query="退款与换货区别", llm_factory=_factory(llm))

    assert caught.value.code == ErrorCode.MODEL_CALL_FAILED


def test_system_prompt_is_universal_and_mentions_core_rules() -> None:
    """系统提示词必须包含通用拆解、direct 可选改写、实体轴对比、前置锚点保留与防语料泄露规则。"""

    assert "no_content" in _SYSTEM_PROMPT
    assert "direct" in _SYSTEM_PROMPT
    assert "decompose" in _SYSTEM_PROMPT
    assert "rewritten_query" in _SYSTEM_PROMPT
    assert "10~25" in _SYSTEM_PROMPT
    for keyword in ("区别", "对比", "兼容", "按实体", "属性维度", "前置"):
        assert keyword in _SYSTEM_PROMPT
    for pronoun in ("它", "前者", "两者"):
        assert pronoun in _SYSTEM_PROMPT
    for forbidden in ("星云", "星穹", "XR-", "NG-", "E1025", "ALM-", "CAB-", "Nebula", "Aero"):
        assert forbidden not in _SYSTEM_PROMPT


# ──────────────────────────────────────────────── direct rewritten_query 收敛规则


@pytest.mark.asyncio
async def test_plan_decompose_direct_keeps_normalized_distinct_rewritten_query() -> None:
    """``action="direct"`` 时保留空白规范化后非空且不同于原句的 ``rewritten_query``。"""

    llm = _StubLLM(
        {
            "intent": "search",
            "action": "direct",
            "sub_queries": [],
            "rewritten_query": "  无线连接超时   故障排查步骤  ",
            "reason": None,
        }
    )

    outcome = await plan_decompose(
        query="这玩意老是连不上网咋回事啊",
        llm_factory=_factory(llm),
    )

    assert outcome.action == ACTION_DIRECT
    assert outcome.sub_queries == ()
    assert outcome.rewritten_query == "无线连接超时 故障排查步骤"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "raw_rewritten"),
    [
        ("退款多久到账", None),
        ("退款多久到账", ""),
        ("退款多久到账", "   \t\n  "),
        ("  退款   多久到账 ", "退款 多久到账"),
    ],
)
async def test_plan_decompose_direct_coerces_blank_or_identical_rewritten_query_to_none(
    query: str,
    raw_rewritten: str | None,
) -> None:
    """空白或与原句空白规范化后一致的 ``rewritten_query`` 一律归一为 ``None``。"""

    llm = _StubLLM(
        {
            "intent": "search",
            "action": "direct",
            "sub_queries": [],
            "rewritten_query": raw_rewritten,
            "reason": None,
        }
    )

    outcome = await plan_decompose(query=query, llm_factory=_factory(llm))

    assert outcome.action == ACTION_DIRECT
    assert outcome.rewritten_query is None


@pytest.mark.asyncio
async def test_plan_decompose_decompose_action_ignores_rewritten_query() -> None:
    """``action="decompose"`` 产出 >= 2 条子查询时强制忽略 ``rewritten_query``。"""

    llm = _StubLLM(
        {
            "intent": "search",
            "action": "decompose",
            "sub_queries": ["方案 A 费用", "方案 B 费用"],
            "rewritten_query": "不应该保留的单句改写",
            "reason": None,
        }
    )

    outcome = await plan_decompose(query="方案 A 和方案 B 各自怎么收费", llm_factory=_factory(llm))

    assert outcome.action == ACTION_DECOMPOSE
    assert outcome.sub_queries == ("方案 A 费用", "方案 B 费用")
    assert outcome.rewritten_query is None


@pytest.mark.asyncio
async def test_plan_decompose_folded_single_sub_query_preserves_denoised_rewritten_query() -> None:
    """折叠单条去噪子查询回 ``direct`` 时，不浪费模型已做的书面化去噪，保留为 ``rewritten_query``。"""

    llm = _StubLLM(
        {
            "intent": "search",
            "action": "decompose",
            "sub_queries": ["  账户注销   申请条件与流程  ", "账户注销 申请条件与流程"],
            "rewritten_query": None,
            "reason": None,
        }
    )

    outcome = await plan_decompose(
        query="不想用了号怎么彻底销掉",
        llm_factory=_factory(llm),
    )

    assert outcome.action == ACTION_DIRECT
    assert outcome.sub_queries == ()
    assert outcome.rewritten_query == "账户注销 申请条件与流程"


@pytest.mark.asyncio
async def test_plan_decompose_folded_identical_single_sub_query_yields_none_rewritten_query() -> (
    None
):
    """折叠单条子查询与原句规范化后一致时，``rewritten_query`` 归一为 ``None``。"""

    llm = _StubLLM(
        {
            "intent": "search",
            "action": "decompose",
            "sub_queries": ["退款流程是什么"],
            "rewritten_query": None,
            "reason": None,
        }
    )

    outcome = await plan_decompose(query="  退款流程是什么  ", llm_factory=_factory(llm))

    assert outcome.action == ACTION_DIRECT
    assert outcome.sub_queries == ()
    assert outcome.rewritten_query is None


@pytest.mark.asyncio
async def test_plan_decompose_folded_empty_sub_queries_keeps_distinct_rewritten_query() -> None:
    """``action="decompose"`` 但 ``sub_queries`` 为空折叠回 ``direct`` 时，若带去噪 ``rewritten_query`` 则保留。"""

    llm = _StubLLM(
        {
            "intent": "search",
            "action": "decompose",
            "sub_queries": [],
            "rewritten_query": "企业账号权限回收规则",
            "reason": None,
        }
    )

    outcome = await plan_decompose(query="员工离职号怎么收回", llm_factory=_factory(llm))

    assert outcome.action == ACTION_DIRECT
    assert outcome.sub_queries == ()
    assert outcome.rewritten_query == "企业账号权限回收规则"
