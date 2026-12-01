"""#267 (T4)：受控 Research 独立预算参数、全局硬上限与自洽校验单测。

验证公共契约接缝：
1. ``research_limits`` 的全局硬上下限、不可变 ``ResearchLimits`` 与 ``validate_research_limits``；
2. ``ensure_policy_consistent`` 在配置期拒绝越界或自相矛盾的 Research 参数（20015）；
3. ``research_limits_of`` 从 ``KeyPolicySnapshot`` 解析生效预算并受全局硬上限封顶；
4. ``run_research(..., limits=...)`` 按注入的 ``ResearchLimits`` 约束要点、首轮/补证查询、
   补证轮数、模型调用上限与阶段预算。
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from app.services.research_limits import (
    DEFAULT_RESEARCH_LIMITS,
    MAX_FIRST_ROUND_QUERIES,
    MAX_FOLLOWUP_QUERIES,
    MAX_FOLLOWUP_ROUNDS,
    MAX_MODEL_CALLS,
    MAX_POINTS,
    RESEARCH_LIMIT_BOUNDS,
    RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT,
    RESEARCH_MAX_FIRST_ROUND_QUERIES_MAX,
    RESEARCH_MAX_FIRST_ROUND_QUERIES_MIN,
    RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT,
    RESEARCH_MAX_FOLLOWUP_QUERIES_MAX,
    RESEARCH_MAX_FOLLOWUP_QUERIES_MIN,
    RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT,
    RESEARCH_MAX_FOLLOWUP_ROUNDS_MAX,
    RESEARCH_MAX_FOLLOWUP_ROUNDS_MIN,
    RESEARCH_MAX_MODEL_CALLS_DEFAULT,
    RESEARCH_MAX_MODEL_CALLS_MAX,
    RESEARCH_MAX_MODEL_CALLS_MIN,
    RESEARCH_MAX_POINTS_DEFAULT,
    RESEARCH_MAX_POINTS_MAX,
    RESEARCH_MAX_POINTS_MIN,
    RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT,
    RESEARCH_STAGE_BUDGET_SECONDS_MAX,
    RESEARCH_STAGE_BUDGET_SECONDS_MIN,
    STAGE_BUDGET_SECONDS,
    ResearchLimits,
    validate_research_limits,
)


def test_global_bounds_and_default_limits_match_spec() -> None:
    assert (
        RESEARCH_MAX_POINTS_MIN,
        RESEARCH_MAX_POINTS_DEFAULT,
        RESEARCH_MAX_POINTS_MAX,
    ) == (1, 5, 6)
    assert (
        RESEARCH_MAX_FIRST_ROUND_QUERIES_MIN,
        RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT,
        RESEARCH_MAX_FIRST_ROUND_QUERIES_MAX,
    ) == (1, 4, 5)
    assert (
        RESEARCH_MAX_FOLLOWUP_ROUNDS_MIN,
        RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT,
        RESEARCH_MAX_FOLLOWUP_ROUNDS_MAX,
    ) == (0, 2, 3)
    assert (
        RESEARCH_MAX_FOLLOWUP_QUERIES_MIN,
        RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT,
        RESEARCH_MAX_FOLLOWUP_QUERIES_MAX,
    ) == (1, 2, 4)
    assert (
        RESEARCH_MAX_MODEL_CALLS_MIN,
        RESEARCH_MAX_MODEL_CALLS_DEFAULT,
        RESEARCH_MAX_MODEL_CALLS_MAX,
    ) == (2, 5, 7)
    assert (
        RESEARCH_STAGE_BUDGET_SECONDS_MIN,
        RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT,
        RESEARCH_STAGE_BUDGET_SECONDS_MAX,
    ) == (15, 90, 180)

    assert DEFAULT_RESEARCH_LIMITS == ResearchLimits(
        max_points=5,
        max_first_round_queries=4,
        max_followup_rounds=2,
        max_followup_queries=2,
        max_model_calls=5,
        stage_budget_seconds=90,
    )
    assert DEFAULT_RESEARCH_LIMITS.max_total_searches == 8
    assert DEFAULT_RESEARCH_LIMITS.as_dict() == {
        "max_points": 5,
        "max_first_round_queries": 4,
        "max_followup_rounds": 2,
        "max_followup_queries": 2,
        "max_model_calls": 5,
        "stage_budget_seconds": 90,
    }
    assert set(RESEARCH_LIMIT_BOUNDS) == {
        "research_max_points",
        "research_max_first_round_queries",
        "research_max_followup_rounds",
        "research_max_followup_queries",
        "research_max_model_calls",
        "research_stage_budget_seconds",
    }

    # 兼容既有 v1 状态机与历史评测脚本引用的模块级常量。
    assert (
        MAX_POINTS,
        MAX_FIRST_ROUND_QUERIES,
        MAX_FOLLOWUP_ROUNDS,
        MAX_FOLLOWUP_QUERIES,
        MAX_MODEL_CALLS,
        STAGE_BUDGET_SECONDS,
    ) == (5, 3, 1, 2, 4, 90)


def test_research_limits_is_immutable() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        DEFAULT_RESEARCH_LIMITS.max_points = 3  # type: ignore[misc]


@pytest.mark.parametrize(
    "limits",
    [
        DEFAULT_RESEARCH_LIMITS,
        ResearchLimits(
            max_points=1,
            max_first_round_queries=1,
            max_followup_rounds=0,
            max_followup_queries=1,
            max_model_calls=2,
            stage_budget_seconds=15,
        ),
        ResearchLimits(
            max_points=6,
            max_first_round_queries=5,
            max_followup_rounds=3,
            max_followup_queries=4,
            max_model_calls=7,
            stage_budget_seconds=180,
        ),
        ResearchLimits(
            max_points=5,
            max_first_round_queries=4,
            max_followup_rounds=1,
            max_followup_queries=2,
            max_model_calls=4,
            stage_budget_seconds=90,
        ),
        ResearchLimits(
            max_points=5,
            max_first_round_queries=4,
            max_followup_rounds=3,
            max_followup_queries=2,
            max_model_calls=6,
            stage_budget_seconds=90,
        ),
    ],
)
def test_validate_research_limits_accepts_valid_configurations(limits: ResearchLimits) -> None:
    assert validate_research_limits(limits) == limits


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_points": 0},
        {"max_points": 7},
        {"max_points": True},
        {"max_points": 3.5},
        {"max_first_round_queries": 0},
        {"max_first_round_queries": 6},
        {"max_followup_rounds": -1},
        {"max_followup_rounds": 4},
        {"max_followup_queries": 0},
        {"max_followup_queries": 5},
        {"max_model_calls": 1},
        {"max_model_calls": 8},
        {"stage_budget_seconds": 14},
        {"stage_budget_seconds": 181},
        # 模型调用上限低于补证轮数所需的最低轮次调用（0 轮至少 2 次；R>=1 轮需 Plan+Judge+R×Rejudge+Finalizer = R+3）
        {"max_followup_rounds": 1, "max_model_calls": 2},
        {"max_followup_rounds": 1, "max_model_calls": 3},
        {"max_followup_rounds": 2, "max_model_calls": 3},
        {"max_followup_rounds": 2, "max_model_calls": 4},
        {"max_followup_rounds": 3, "max_model_calls": 4},
        {"max_followup_rounds": 3, "max_model_calls": 5},
    ],
)
def test_validate_research_limits_rejects_out_of_bounds_or_inconsistent(
    kwargs: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        validate_research_limits(**kwargs)


# ─────────────────────────── 配置期自洽校验（ensure_policy_consistent → 20015）


def test_ensure_policy_consistent_accepts_valid_research_limit_bounds() -> None:
    from app.models.plan import PLAN_PRESETS, PLAN_PRO
    from app.services.profile_policy import ensure_policy_consistent
    from tests.support.policy import policy as support_policy

    plan = PLAN_PRESETS[PLAN_PRO]
    ensure_policy_consistent(
        policy=support_policy(
            research_allowed=True,
            research_max_points=1,
            research_max_first_round_queries=1,
            research_max_followup_rounds=0,
            research_max_followup_queries=1,
            research_max_model_calls=2,
            research_stage_budget_seconds=15,
        ),
        plan=plan,
    )
    ensure_policy_consistent(
        policy=support_policy(
            research_allowed=True,
            research_max_points=6,
            research_max_first_round_queries=5,
            research_max_followup_rounds=3,
            research_max_followup_queries=4,
            research_max_model_calls=7,
            research_stage_budget_seconds=180,
        ),
        plan=plan,
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"research_max_points": 0},
        {"research_max_points": 7},
        {"research_max_first_round_queries": 0},
        {"research_max_first_round_queries": 6},
        {"research_max_followup_rounds": -1},
        {"research_max_followup_rounds": 4},
        {"research_max_followup_queries": 0},
        {"research_max_followup_queries": 5},
        {"research_max_model_calls": 1},
        {"research_max_model_calls": 8},
        {"research_stage_budget_seconds": 14},
        {"research_stage_budget_seconds": 181},
        {"research_max_followup_rounds": 1, "research_max_model_calls": 3},
        {"research_max_followup_rounds": 2, "research_max_model_calls": 3},
        {"research_max_followup_rounds": 2, "research_max_model_calls": 4},
        {"research_max_followup_rounds": 3, "research_max_model_calls": 4},
        {"research_max_followup_rounds": 3, "research_max_model_calls": 5},
    ],
)
def test_ensure_policy_consistent_rejects_invalid_research_limits_with_20015(
    overrides: dict[str, Any],
) -> None:
    from app.core.exceptions import AppError, ErrorCode
    from app.models.plan import PLAN_PRESETS, PLAN_PRO
    from app.services.profile_policy import ensure_policy_consistent
    from tests.support.policy import policy as support_policy

    plan = PLAN_PRESETS[PLAN_PRO]
    with pytest.raises(AppError) as exc_info:
        ensure_policy_consistent(
            policy=support_policy(research_allowed=True, **overrides),
            plan=plan,
        )
    assert exc_info.value.code == ErrorCode.PARAM_ERROR


# ─────────────────────────── 运行时解析（research_limits_of）与硬上限夹紧


def test_research_limits_of_reads_snapshot_and_enforces_hard_ceiling() -> None:
    from app.services.retrieval_options import research_limits_of
    from tests.support.policy import policy as support_policy

    custom = support_policy(
        research_max_points=6,
        research_max_first_round_queries=5,
        research_max_followup_rounds=3,
        research_max_followup_queries=4,
        research_max_model_calls=7,
        research_stage_budget_seconds=120,
    )
    assert research_limits_of(custom) == ResearchLimits(
        max_points=6,
        max_first_round_queries=5,
        max_followup_rounds=3,
        max_followup_queries=4,
        max_model_calls=7,
        stage_budget_seconds=120,
    )

    # 防御性硬封顶：即便绕过写入校验构造了超限快照，运行时仍绝不突破全局硬上限。
    bypassed = support_policy(
        research_max_points=99,
        research_max_first_round_queries=99,
        research_max_followup_rounds=99,
        research_max_followup_queries=99,
        research_max_model_calls=99,
        research_stage_budget_seconds=9999,
    )
    assert research_limits_of(bypassed) == ResearchLimits(
        max_points=6,
        max_first_round_queries=5,
        max_followup_rounds=3,
        max_followup_queries=4,
        max_model_calls=7,
        stage_budget_seconds=180,
    )

    # 防御性自洽夹紧：绕过写入校验构造了低模型调用上限时，按 R=0->2 / R>=1->R+3 自动抬升。
    inconsistent_r2 = support_policy(
        research_max_followup_rounds=2,
        research_max_model_calls=2,
    )
    assert research_limits_of(inconsistent_r2).max_model_calls == 5

    inconsistent_r3 = support_policy(
        research_max_followup_rounds=3,
        research_max_model_calls=4,
    )
    assert research_limits_of(inconsistent_r3).max_model_calls == 6

    inconsistent_r0 = support_policy(
        research_max_followup_rounds=0,
        research_max_model_calls=0,
    )
    assert research_limits_of(inconsistent_r0).max_model_calls == 2


# ─────────────────────────── 状态机消费自定义 ResearchLimits（run_research）


@pytest.mark.asyncio
async def test_run_research_enforces_injected_limits() -> None:
    from app.providers.llm.base import LLMProvider
    from app.services.research import CoverageJudgement, ResearchPlan, run_research
    from app.services.research_limits import StopReason

    class _LLM(LLMProvider):
        def __init__(self, responses: list[Any]) -> None:
            self._responses = list(responses)
            self.calls: list[str] = []

        async def chat_structured(self, schema: Any, *, system: str, user: str) -> Any:
            self.calls.append(schema.__name__)
            return self._responses.pop(0)

        async def chat_json(self, *, system: str, user: str) -> dict[str, Any]:
            raise NotImplementedError

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        return [
            {
                "document_id": f"doc-{sub_query}",
                "chunk_id": f"chunk-{sub_query}",
                "kb_id": "kb-a",
                "title": "退款政策",
                "content": f"{sub_query} 正文",
                "score": 0.9,
                "section_id": f"sec-{sub_query}",
                "heading_path": "退款",
            }
        ]

    # 1) 自定义 max_points=2、max_first_round_queries=1、max_followup_rounds=0 →
    #    只保留前 2 个要点、首轮只跑 1 条查询，覆盖判定发现缺口后因补证轮数=0 直接停在 max_rounds。
    plan_raw = ResearchPlan(
        points=["要点1", "要点2", "要点3", "要点4"],
        queries=[
            {"point": 1, "query": "查询1"},
            {"point": 2, "query": "查询2"},
        ],
    )
    judge_raw = CoverageJudgement(
        points=[
            {"point": 1, "status": "supported", "materials": [1]},
            {"point": 2, "status": "none", "materials": []},
        ],
        queries=[{"point": 2, "query": "补证2"}],
    )
    answer_raw = {
        "blocks": [
            {"text": "要点1 已有材料。", "kind": "supported", "primary": [1], "supporting": []},
            {"text": "要点2 材料不足。", "kind": "insufficient", "primary": [], "supporting": []},
        ]
    }
    llm = _LLM([plan_raw, judge_raw, answer_raw])
    tight = ResearchLimits(
        max_points=2,
        max_first_round_queries=1,
        max_followup_rounds=0,
        max_followup_queries=1,
        max_model_calls=3,
        stage_budget_seconds=30,
    )

    outcome = await run_research(
        query="测试自定义预算",
        tenant_id="tenant_demo",
        search=_search,
        llm_factory=lambda: _async_return(llm),
        limits=tight,
    )

    assert len(outcome.points) == 2
    assert outcome.searches == 1
    assert outcome.followup_rounds == 0
    assert outcome.stop_reason is StopReason.MAX_ROUNDS
    assert outcome.model_calls == 3

    # 2) 自定义 stage_budget_seconds=15：单次子检索把时钟推进 20 秒即在下一阶段前触发 timeout。
    now = [100.0]

    async def _slow_search(sub_query: str) -> list[dict[str, Any]]:
        now[0] += 20.0
        return await _search(sub_query)

    llm_timeout = _LLM([plan_raw])
    outcome_timeout = await run_research(
        query="测试自定义时间预算",
        tenant_id="tenant_demo",
        search=_slow_search,
        llm_factory=lambda: _async_return(llm_timeout),
        clock=lambda: now[0],
        limits=ResearchLimits(
            max_points=2,
            max_first_round_queries=1,
            max_followup_rounds=0,
            max_followup_queries=1,
            max_model_calls=3,
            stage_budget_seconds=15,
        ),
    )
    assert outcome_timeout.stop_reason is StopReason.TIMEOUT
    assert outcome_timeout.model_calls == 1


async def _async_return(value: Any) -> Any:
    return value
