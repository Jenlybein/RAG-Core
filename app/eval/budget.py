"""评测跑前预算预估与超限拦截（ADR-0037）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

from app.eval._helpers import normalize_stage_key


@dataclass(frozen=True, slots=True)
class CostRates:
    """单次模型调用预估单价（美元）。"""

    embedding_per_call: float = 0.00002
    rerank_per_call: float = 0.0001
    llm_per_call: float = 0.001


@dataclass(frozen=True, slots=True)
class BudgetThresholds:
    """跑前预算熔断阈值；任一项超出即需显式确认。"""

    max_total_calls: int = 1500
    max_llm_calls: int = 150
    max_estimated_cost_usd: float = 0.5


@dataclass(frozen=True, slots=True)
class StageBudgetEstimate:
    """单个阶段的预估调用次数与费用。"""

    stage: str
    question_count: int
    embedding_calls: int
    rerank_calls: int
    llm_calls: int
    total_calls: int
    estimated_cost_usd: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class BudgetEstimate:
    """整套或部分阶梯的跑前预算预估结果。"""

    stages: tuple[StageBudgetEstimate, ...]
    question_count: int
    avg_sub_queries: int
    total_embedding_calls: int
    total_rerank_calls: int
    total_llm_calls: int
    total_calls: int
    estimated_cost_usd: float
    thresholds: BudgetThresholds
    exceeded_reasons: tuple[str, ...]
    requires_confirmation: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "stages": [s.to_dict() for s in self.stages],
            "question_count": self.question_count,
            "avg_sub_queries": self.avg_sub_queries,
            "total_embedding_calls": self.total_embedding_calls,
            "total_rerank_calls": self.total_rerank_calls,
            "total_llm_calls": self.total_llm_calls,
            "total_calls": self.total_calls,
            "estimated_cost_usd": round(self.estimated_cost_usd, 6),
            "thresholds": asdict(self.thresholds),
            "exceeded_reasons": list(self.exceeded_reasons),
            "requires_confirmation": self.requires_confirmation,
        }


class BudgetExceededError(RuntimeError):
    """预估调用次数或费用超出预算阈值且未显式确认时抛出。"""

    def __init__(self, estimate: BudgetEstimate) -> None:
        self.estimate = estimate
        reasons = "；".join(estimate.exceeded_reasons)
        super().__init__(f"评测预算超出阈值（{reasons}），需显式确认后方可执行。")


def estimate_cost_from_calls(
    embedding_calls: int,
    rerank_calls: int,
    llm_calls: int,
    *,
    rates: CostRates | None = None,
) -> float:
    """按实际或预估调用次数计算总费用（美元）。"""
    resolved = rates or CostRates()
    return (
        max(0, embedding_calls) * resolved.embedding_per_call
        + max(0, rerank_calls) * resolved.rerank_per_call
        + max(0, llm_calls) * resolved.llm_per_call
    )


def _per_question_calls(stage_key: str, *, avg_sub_queries: int) -> tuple[int, int, int]:
    """返回单题的 ``(embedding_calls, rerank_calls, llm_calls)`` 预估值。"""
    if stage_key in ("stage0", "stage1", "stage2"):
        return (1, 0, 0)
    if stage_key in ("stage3", "stage4"):
        return (1, 1, 0)
    if stage_key == "stage5":
        # 查询改写（上界）：1 次 LLM 改写 + 原句与改写句共 2 次向量嵌入 + 双路并行重排最多 2 次
        return (2, 2, 1)
    if stage_key == "stage6":
        # 子问题分解：1 次 LLM 规划 + N 次子检索嵌入 + N 次子检索重排
        sub_n = max(1, avg_sub_queries)
        return (sub_n, sub_n, 1)
    if stage_key == "stage7":
        # 受控 Research v2（上界）：基于 DEFAULT_RESEARCH_LIMITS 最大子检索次数与最大模型调用次数
        from app.services.research_limits import DEFAULT_RESEARCH_LIMITS

        max_searches = DEFAULT_RESEARCH_LIMITS.max_total_searches
        max_llm = DEFAULT_RESEARCH_LIMITS.max_model_calls
        return (max_searches, max_searches, max_llm)
    raise ValueError(f"不支持的评测阶段: {stage_key!r}")


def _build_budget_estimate(
    stage_estimates: Sequence[StageBudgetEstimate],
    *,
    question_count: int,
    avg_sub_queries: int,
    thresholds: BudgetThresholds | None,
) -> BudgetEstimate:
    resolved_thresholds = thresholds or BudgetThresholds()
    total_emb = sum(s.embedding_calls for s in stage_estimates)
    total_rr = sum(s.rerank_calls for s in stage_estimates)
    total_llm = sum(s.llm_calls for s in stage_estimates)
    total_calls = total_emb + total_rr + total_llm
    total_cost = sum(s.estimated_cost_usd for s in stage_estimates)

    exceeded: list[str] = []
    if total_calls > resolved_thresholds.max_total_calls:
        exceeded.append(f"总模型调用 {total_calls} > 阈值 {resolved_thresholds.max_total_calls}")
    if total_llm > resolved_thresholds.max_llm_calls:
        exceeded.append(f"LLM 调用 {total_llm} > 阈值 {resolved_thresholds.max_llm_calls}")
    if total_cost > resolved_thresholds.max_estimated_cost_usd:
        exceeded.append(
            f"预估费用 ${total_cost:.4f} > 阈值 ${resolved_thresholds.max_estimated_cost_usd:.4f}"
        )

    return BudgetEstimate(
        stages=tuple(stage_estimates),
        question_count=question_count,
        avg_sub_queries=avg_sub_queries,
        total_embedding_calls=total_emb,
        total_rerank_calls=total_rr,
        total_llm_calls=total_llm,
        total_calls=total_calls,
        estimated_cost_usd=round(total_cost, 6),
        thresholds=resolved_thresholds,
        exceeded_reasons=tuple(exceeded),
        requires_confirmation=bool(exceeded),
    )


def estimate_ladder_budget(
    stages: Sequence[str],
    *,
    question_count: int,
    avg_sub_queries: int = 3,
    rates: CostRates | None = None,
    thresholds: BudgetThresholds | None = None,
) -> BudgetEstimate:
    """在执行前估算给定阶段集合的模型调用次数、预估费用与超限状态。"""
    if question_count < 0:
        raise ValueError("question_count 不能为负数")
    if avg_sub_queries < 1:
        raise ValueError("avg_sub_queries 必须 >= 1")

    resolved_rates = rates or CostRates()
    stage_estimates: list[StageBudgetEstimate] = []
    for raw_stage in stages:
        key = normalize_stage_key(raw_stage)
        emb_q, rr_q, llm_q = _per_question_calls(key, avg_sub_queries=avg_sub_queries)
        emb_total = emb_q * question_count
        rr_total = rr_q * question_count
        llm_total = llm_q * question_count
        calls_total = emb_total + rr_total + llm_total
        cost = estimate_cost_from_calls(emb_total, rr_total, llm_total, rates=resolved_rates)
        stage_estimates.append(
            StageBudgetEstimate(
                stage=key,
                question_count=question_count,
                embedding_calls=emb_total,
                rerank_calls=rr_total,
                llm_calls=llm_total,
                total_calls=calls_total,
                estimated_cost_usd=round(cost, 6),
            )
        )

    return _build_budget_estimate(
        stage_estimates,
        question_count=question_count,
        avg_sub_queries=avg_sub_queries,
        thresholds=thresholds,
    )


def estimate_suite_r_budget(
    *,
    question_count: int,
    conditions: Sequence[str] = ("A", "B", "C"),
    dry_run: bool = False,
    rates: CostRates | None = None,
    thresholds: BudgetThresholds | None = None,
) -> BudgetEstimate:
    """估算 Suite R 受控缺口评测的模型调用次数与预估费用。"""
    if question_count < 0:
        raise ValueError("question_count 不能为负数")
    conds = tuple(c.strip().upper() for c in conditions if c.strip())
    if not conds:
        raise ValueError("Suite R 至少需要一个评测条件（A/B/C）")
    invalid = [c for c in conds if c not in {"A", "B", "C"}]
    if invalid:
        raise ValueError(f"不支持的 Suite R 条件: {', '.join(invalid)}")

    resolved_rates = rates or CostRates()
    llm_calls = 0 if dry_run else question_count * len(conds)
    cost = estimate_cost_from_calls(0, 0, llm_calls, rates=resolved_rates)
    stage_estimates = [
        StageBudgetEstimate(
            stage="suite_r",
            question_count=question_count,
            embedding_calls=0,
            rerank_calls=0,
            llm_calls=llm_calls,
            total_calls=llm_calls,
            estimated_cost_usd=round(cost, 6),
        )
    ]
    return _build_budget_estimate(
        stage_estimates,
        question_count=question_count,
        avg_sub_queries=1,
        thresholds=thresholds,
    )


def enforce_budget_guardrail(estimate: BudgetEstimate, *, confirmed: bool = False) -> None:
    """预算超限时要求显式确认，未确认则拦截并抛出 ``BudgetExceededError``。"""
    if estimate.requires_confirmation and not confirmed:
        raise BudgetExceededError(estimate)
