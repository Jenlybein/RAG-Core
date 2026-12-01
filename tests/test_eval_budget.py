"""app/eval 跑前预算预估与超限拦截的单元测试（零 PG / ES / LLM 依赖）。"""

from __future__ import annotations

import pytest

from app.eval.budget import (
    BudgetExceededError,
    BudgetThresholds,
    CostRates,
    enforce_budget_guardrail,
    estimate_cost_from_calls,
    estimate_ladder_budget,
)


def test_estimate_ladder_budget_computes_per_stage_calls_and_cost() -> None:
    """按 Stage 0~6 单变量递进口径准确预估每阶段与总计的模型调用次数和费用。"""
    rates = CostRates(
        embedding_per_call=0.0001,
        rerank_per_call=0.001,
        llm_per_call=0.01,
    )
    thresholds = BudgetThresholds(
        max_total_calls=10_000,
        max_llm_calls=1_000,
        max_estimated_cost_usd=100.0,
    )
    est = estimate_ladder_budget(
        ["stage0", "stage2", "stage3", "stage5", "stage6"],
        question_count=10,
        avg_sub_queries=3,
        rates=rates,
        thresholds=thresholds,
    )

    assert est.requires_confirmation is False
    assert est.exceeded_reasons == ()

    by_stage = {s.stage: s for s in est.stages}
    # stage0: vector only -> 10 embed, 0 rerank, 0 llm
    assert by_stage["stage0"].embedding_calls == 10
    assert by_stage["stage0"].rerank_calls == 0
    assert by_stage["stage0"].llm_calls == 0

    # stage2: hybrid RRF -> 10 embed, 0 rerank, 0 llm
    assert by_stage["stage2"].embedding_calls == 10
    assert by_stage["stage2"].rerank_calls == 0
    assert by_stage["stage2"].llm_calls == 0

    # stage3: +rerank -> 10 embed, 10 rerank, 0 llm
    assert by_stage["stage3"].embedding_calls == 10
    assert by_stage["stage3"].rerank_calls == 10
    assert by_stage["stage3"].llm_calls == 0

    # stage5: +rewrite（上界）-> 20 embed (原句+改写句), 20 rerank (双路并行重排上界), 10 llm
    assert by_stage["stage5"].embedding_calls == 20
    assert by_stage["stage5"].rerank_calls == 20
    assert by_stage["stage5"].llm_calls == 10

    # stage6: +decompose (avg 3 sub-queries) -> 30 embed, 30 rerank, 10 llm
    assert by_stage["stage6"].embedding_calls == 30
    assert by_stage["stage6"].rerank_calls == 30
    assert by_stage["stage6"].llm_calls == 10

    assert est.total_embedding_calls == 80
    assert est.total_rerank_calls == 60
    assert est.total_llm_calls == 20
    assert est.total_calls == 160
    expected_cost = estimate_cost_from_calls(80, 60, 20, rates=rates)
    assert est.estimated_cost_usd == pytest.approx(expected_cost)
    assert est.estimated_cost_usd == pytest.approx(80 * 0.0001 + 60 * 0.001 + 20 * 0.01)


def test_budget_guardrail_blocks_when_exceeded_without_confirmation() -> None:
    """超出预算阈值时 requires_confirmation=True，未显式确认必须拦截并抛出 BudgetExceededError。"""
    est = estimate_ladder_budget(
        ["stage5", "stage6"],
        question_count=100,
        thresholds=BudgetThresholds(
            max_total_calls=500,
            max_llm_calls=150,
            max_estimated_cost_usd=0.05,
        ),
    )

    assert est.requires_confirmation is True
    assert len(est.exceeded_reasons) >= 1

    with pytest.raises(BudgetExceededError):
        enforce_budget_guardrail(est, confirmed=False)

    # 显式确认后放行
    enforce_budget_guardrail(est, confirmed=True)


def test_estimate_ladder_budget_supports_stage7_based_on_default_research_limits() -> None:
    """stage7 预算估算基于 DEFAULT_RESEARCH_LIMITS 上界（最大子检索数与最大模型调用数）。"""
    from app.services.research_limits import DEFAULT_RESEARCH_LIMITS

    rates = CostRates(
        embedding_per_call=0.0001,
        rerank_per_call=0.001,
        llm_per_call=0.01,
    )
    est = estimate_ladder_budget(
        ["stage7"],
        question_count=10,
        rates=rates,
        thresholds=BudgetThresholds(
            max_total_calls=10_000,
            max_llm_calls=1_000,
            max_estimated_cost_usd=100.0,
        ),
    )

    assert len(est.stages) == 1
    s7 = est.stages[0]
    assert s7.stage == "stage7"
    # DEFAULT_RESEARCH_LIMITS: max_first_round_queries(4) + max_followup_rounds(2)*max_followup_queries(2) = 8 searches, max_model_calls = 5
    assert s7.embedding_calls == 10 * DEFAULT_RESEARCH_LIMITS.max_total_searches
    assert s7.rerank_calls == 10 * DEFAULT_RESEARCH_LIMITS.max_total_searches
    assert s7.llm_calls == 10 * DEFAULT_RESEARCH_LIMITS.max_model_calls
    assert s7.total_calls == s7.embedding_calls + s7.rerank_calls + s7.llm_calls
    expected_cost = estimate_cost_from_calls(
        s7.embedding_calls, s7.rerank_calls, s7.llm_calls, rates=rates
    )
    assert est.estimated_cost_usd == pytest.approx(expected_cost)
