"""受控 Research 的 LangGraph 有界图编排与公开执行入口（ADR-0029 / ADR-0039）。

```text
START → plan ─┬─ route=direct & 单要点 ──→ direct_search ──→ synthesize → END
              └─ parallel / multihop ────→ initial_search → judge ─┬─ 需补证 ──→ followup → recheck ─┐
                                                                    │              ▲                  │
                                                                    │              └── 仍需继续补证 ───┘
                                                                    └─ 齐备 / 达上限 / 无新证 ────────→ synthesize → END
```

关键约束（ADR-0039）：
* 无状态内存 ``StateGraph``（不启用 Checkpointer，不落盘大文本检索正文）；
* ``langgraph`` 在 :func:`build_research_graph` 内惰性导入并缓存编译图，``import app.main`` 零冷启动开销；
* ADR-0029 六项预算上限与条件边是唯一停机权威，``recursion_limit`` 仅作防御性安全网，永不暴露 ``GraphRecursionError``。
"""

from __future__ import annotations

import sys
import time
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

import structlog

from app.services.citation_blocks import COMPLETENESS_MISSING
from app.services.research.nodes import (
    call_finalize_once,
    call_judge_once,
    direct_search_node,
    followup_node,
    initial_search_node,
    judge_node,
    plan_node,
    recheck_node,
    route_after_followup,
    route_after_initial_search,
    route_after_judge,
    route_after_plan,
    route_after_recheck,
    synthesize_node,
)
from app.services.research.state import (
    ROUTE_PARALLEL,
    SUPPORT_UNKNOWN,
    Clock,
    ControlledFinalizeResult,
    ControlledJudgeResult,
    DirectSearchCallable,
    LLMFactory,
    PlanPoint,
    PointVerdict,
    ResearchOutcome,
    ResearchRuntime,
    ResearchState,
    SearchCallable,
    _dedupe,
    _default_llm_factory,
    _gap_point_ids,
)
from app.services.research_limits import (
    DEFAULT_RESEARCH_LIMITS,
    MAX_FIRST_ROUND_QUERIES,
    MAX_FOLLOWUP_QUERIES,
    MAX_FOLLOWUP_ROUNDS,
    MAX_MODEL_CALLS,
    MAX_POINTS,
    STAGE_BUDGET_SECONDS,
    ResearchLimits,
    StopReason,
)
from app.services.trace_identity import tenant_fingerprint

logger = structlog.get_logger(__name__)


def compute_recursion_limit(limits: ResearchLimits) -> int:
    """防御性递归安全网：严格高于有界状态机最大合法步数，永不先于 ADR-0029 预算闸触发。"""

    return max(25, limits.max_followup_rounds * 4 + 12)


@lru_cache(maxsize=1)
def build_research_graph() -> Any:
    """构建并缓存受控 Research 的无状态内存 LangGraph 编译图。"""

    # 惰性导入 langgraph：保持 `import app.main` 零额外启动开销（test_import_budget 契约）。
    from langgraph.graph import END, START, StateGraph

    builder: Any = StateGraph(ResearchState)
    builder.add_node("plan", plan_node)
    builder.add_node("direct_search", direct_search_node)
    builder.add_node("initial_search", initial_search_node)
    builder.add_node("judge", judge_node)
    builder.add_node("followup", followup_node)
    builder.add_node("recheck", recheck_node)
    builder.add_node("synthesize", synthesize_node)

    builder.add_edge(START, "plan")
    builder.add_conditional_edges(
        "plan",
        route_after_plan,
        {
            "direct_search": "direct_search",
            "initial_search": "initial_search",
        },
    )
    builder.add_edge("direct_search", "synthesize")
    builder.add_conditional_edges(
        "initial_search",
        route_after_initial_search,
        {
            "judge": "judge",
            "synthesize": "synthesize",
        },
    )
    builder.add_conditional_edges(
        "judge",
        route_after_judge,
        {
            "followup": "followup",
            "synthesize": "synthesize",
        },
    )
    builder.add_conditional_edges(
        "followup",
        route_after_followup,
        {
            "recheck": "recheck",
            "synthesize": "synthesize",
        },
    )
    builder.add_conditional_edges(
        "recheck",
        route_after_recheck,
        {
            "followup": "followup",
            "synthesize": "synthesize",
        },
    )
    builder.add_edge("synthesize", END)
    return builder.compile()


def render_research_graph_mermaid() -> str:
    """渲染受控 Research 编译图的标准 Mermaid 拓扑图（供文档、验收与排障使用）。"""

    return str(build_research_graph().get_graph().draw_mermaid())


def _resolve_limits(limits: ResearchLimits | None) -> ResearchLimits:
    """解析本次运行的六项硬预算上限；未传时读取包级常量以兼容测试 monkeypatch。"""

    if limits is not None:
        return limits
    pkg = sys.modules.get("app.services.research")
    return ResearchLimits(
        max_points=getattr(pkg, "MAX_POINTS", MAX_POINTS),
        max_first_round_queries=getattr(pkg, "MAX_FIRST_ROUND_QUERIES", MAX_FIRST_ROUND_QUERIES),
        max_followup_rounds=getattr(pkg, "MAX_FOLLOWUP_ROUNDS", MAX_FOLLOWUP_ROUNDS),
        max_followup_queries=getattr(pkg, "MAX_FOLLOWUP_QUERIES", MAX_FOLLOWUP_QUERIES),
        max_model_calls=getattr(pkg, "MAX_MODEL_CALLS", MAX_MODEL_CALLS),
        stage_budget_seconds=getattr(pkg, "STAGE_BUDGET_SECONDS", STAGE_BUDGET_SECONDS),
    )


def _coverage_for_outcome(final_state: Mapping[str, Any]) -> tuple[PointVerdict, ...]:
    """交回给调用方的逐要点判定：判过就是判定本身，没判过就全是 ``unknown``。"""

    if final_state.get("judged"):
        return tuple(final_state.get("coverage") or ())
    points: Sequence[PlanPoint] = final_state.get("points") or ()
    return tuple(PointVerdict(point_id=point.point_id, status=SUPPORT_UNKNOWN) for point in points)


async def run_research(
    *,
    query: str,
    tenant_id: str,
    search: SearchCallable,
    llm_factory: LLMFactory | None = None,
    sub_search_degraded: Sequence[str] = (),
    clock: Clock | None = None,
    limits: ResearchLimits | None = None,
    kb_context: str | None = None,
    direct_search: DirectSearchCallable | None = None,
) -> ResearchOutcome:
    """跑一次「规划 → 并行检索 → 覆盖判定 → 定向补证 → 复查 → 生成引用块」（LangGraph 编排）。

    ``search`` 是注入的检索内核（一次子查询一次调用）；``llm_factory`` 是四阶段共用的
    默认模型工厂（ADR-0032）；``clock`` 是可推进的单调时钟（缺省 ``time.monotonic``）；
    ``sub_search_degraded`` 是检索内核上交的降级原因序列，此处仅做去重与上交。
    """

    effective_limits = _resolve_limits(limits)
    runtime = ResearchRuntime(
        search=search,
        llm_factory=llm_factory or _default_llm_factory,
        clock=clock or time.monotonic,
        limits=effective_limits,
        sub_search_degraded=sub_search_degraded,
        direct_search=direct_search,
    )
    cleaned_kb_context = kb_context.strip() or None if isinstance(kb_context, str) else None
    initial_state: ResearchState = {
        "query": query,
        "tenant_id": tenant_id,
        "kb_context": cleaned_kb_context,
        "route": ROUTE_PARALLEL,
        "is_direct_fast_path": False,
        "rewritten_query": None,
        "plan_reason": None,
        "hop_trace": [],
        "points": [],
        "queries": [],
        "materials": [],
        "delivered_keys": [],
        "material_rounds": [],
        "latest_round": 1,
        "coverage": [],
        "judged": False,
        "proposed_queries": [],
        "searches": 0,
        "followup_rounds": 0,
        "model_calls": 0,
        "next_hop_round": 2,
        "stop_reason": None,
        "tier1_count": 0,
        "answer": None,
        "citations": (),
        "evidence_state": COMPLETENESS_MISSING,
        "answer_rejected_reason": None,
    }

    graph = build_research_graph()
    final_state: dict[str, Any] = await graph.ainvoke(
        initial_state,
        config={
            "configurable": {"runtime": runtime},
            "recursion_limit": compute_recursion_limit(effective_limits),
        },
    )

    reason: StopReason = final_state.get("stop_reason") or StopReason.EVIDENCE_COMPLETE
    coverage = _coverage_for_outcome(final_state)
    points = tuple(final_state.get("points") or ())
    queries = tuple(final_state.get("queries") or ())
    materials = tuple(final_state.get("materials") or ())
    searches = int(final_state.get("searches", 0))
    followup_rounds = int(final_state.get("followup_rounds", 0))
    model_calls = int(final_state.get("model_calls", 0))
    answer: str | None = final_state.get("answer")
    citations: tuple[dict[str, Any], ...] = tuple(final_state.get("citations") or ())
    evidence_state: str = str(final_state.get("evidence_state") or COMPLETENESS_MISSING)
    answer_rejected_reason: str | None = final_state.get("answer_rejected_reason")

    outcome = ResearchOutcome(
        points=points,
        queries=queries,
        materials=materials,
        searches=searches,
        followup_rounds=followup_rounds,
        model_calls=model_calls,
        duration_ms=int(runtime.elapsed() * 1000),
        stop_reason=reason,
        answer=answer,
        citations=citations,
        evidence_state=evidence_state,
        sub_search_degraded=_dedupe(runtime.sub_search_degraded),
        answer_rejected_reason=answer_rejected_reason,
        coverage=coverage,
        route=str(final_state.get("route") or ROUTE_PARALLEL),
        rewritten_query=final_state.get("rewritten_query"),
        plan_reason=final_state.get("plan_reason"),
        hop_trace=tuple(final_state.get("hop_trace") or ()),
    )
    logger.info(
        "research finished",
        tenant=tenant_fingerprint(tenant_id),
        stop_reason=reason.value,
        model_calls=model_calls,
        searches=searches,
        followup_rounds=followup_rounds,
        points=len(points),
        materials=len(materials),
        duration_ms=outcome.duration_ms,
        evidence_state=outcome.evidence_state,
        coverage_gaps=len(outcome.gaps),
        answered=outcome.answer is not None,
        answer_rejected=answer_rejected_reason,
        sub_search_degraded=list(outcome.sub_search_degraded),
    )
    return outcome


async def _noop_controlled_search(_query: str) -> list[dict[str, Any]]:
    return []


async def judge_controlled_pool(
    *,
    query: str,
    tenant_id: str,
    points: Sequence[PlanPoint],
    materials: Sequence[Mapping[str, Any]],
    llm_factory: LLMFactory | None = None,
    limits: ResearchLimits | None = None,
) -> ControlledJudgeResult:
    """在静态受控材料池上执行一次生产路径覆盖判定（复用同一套提示词、校验与缺口推导）。"""

    runtime = ResearchRuntime(
        search=_noop_controlled_search,
        llm_factory=llm_factory or _default_llm_factory,
        clock=time.monotonic,
        limits=limits or DEFAULT_RESEARCH_LIMITS,
    )
    verdicts, proposed, model_calls = await call_judge_once(
        runtime=runtime,
        query=query,
        tenant_id=tenant_id,
        points=list(points),
        materials=[dict(row) for row in materials],
    )
    return ControlledJudgeResult(
        verdicts=tuple(verdicts),
        gaps=_gap_point_ids(verdicts),
        proposed_queries=tuple(proposed),
        model_calls=model_calls,
    )


async def finalize_controlled_pool(
    *,
    query: str,
    tenant_id: str,
    points: Sequence[PlanPoint],
    materials: Sequence[Mapping[str, Any]],
    coverage: Sequence[PointVerdict],
    llm_factory: LLMFactory | None = None,
    limits: ResearchLimits | None = None,
) -> ControlledFinalizeResult:
    """在静态受控材料池与给定覆盖判定上执行一次生产路径引用块合成与缺口闸校验。"""

    runtime = ResearchRuntime(
        search=_noop_controlled_search,
        llm_factory=llm_factory or _default_llm_factory,
        clock=time.monotonic,
        limits=limits or DEFAULT_RESEARCH_LIMITS,
    )
    answer, citations, evidence_state, rejected_reason, model_calls = await call_finalize_once(
        runtime=runtime,
        query=query,
        tenant_id=tenant_id,
        points=list(points),
        materials=[dict(row) for row in materials],
        coverage=list(coverage),
    )
    return ControlledFinalizeResult(
        answer=answer,
        citations=citations,
        evidence_state=evidence_state,
        answer_rejected_reason=rejected_reason,
        model_calls=model_calls,
    )
