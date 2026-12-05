"""受控 Research 的 LangGraph 节点函数与显式路由边（ADR-0029 / ADR-0039）。

本模块包含 7 个语义节点（对应 ADR-0029 六大阶段及 ``direct_search`` 快路径分支）：
1. :func:`plan_node` — 意图判定（``20033``）+ 路由 + 依赖要点 DAG + 首轮查询；
2. :func:`direct_search_node` — ``route=direct`` 单事实快路径单次检索；
3. :func:`initial_search_node` — ``parallel`` / ``multihop`` 首轮并行检索与轮转共识融合；
4. :func:`judge_node` — 首轮逐要点覆盖判定与多跳桥接事实抽取；
5. :func:`followup_node` — 已解锁依赖优先的定向补证查询筛选与并行补证检索；
6. :func:`recheck_node` — 补证捞回新材料后的全量未支撑要点单调复查；
7. :func:`synthesize_node` — Tier 1 → Tier 2 支撑优先重排 + 引用块合成与四条硬校验/缺口闸。

所有节点均为无状态纯函数：只读写纯数据 :class:`ResearchState`，外部依赖统一经
``RunnableConfig["configurable"]["runtime"]`` 里的只读 :class:`ResearchRuntime` 获取。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

import structlog

from app.core.exceptions import AppError, ErrorCode
from app.providers.upstream_errors import extract_upstream_error, upstream_error_data
from app.services.citation_blocks import (
    COMPLETENESS_MISSING,
    FINALIZER_SYSTEM,
    STATUS_SUPPORTED,
    AnswerOut,
    AnswerRejected,
    build_finalizer_prompt,
    finalize_answer,
)
from app.services.query_intent import ensure_search_intent
from app.services.research.evidence import (
    _bound_queries,
    _coerce_coverage,
    _coerce_judged_queries,
    _coerce_plan,
    _plan_intent,
    compact_materials_by_support,
    fresh_queries,
    latest_round_material_indices,
    merge_batches,
    merge_rejudge_verdicts,
    settle_after_followup,
    supported_material_indices,
    targeted_followup,
)
from app.services.research.prompts import (
    _judge_system,
    _planner_system,
    build_judge_prompt,
    build_planner_prompt,
)
from app.services.research.state import (
    ROUTE_DIRECT,
    ROUTE_PARALLEL,
    SUPPORT_NONE,
    SUPPORT_SUPPORTED,
    SUPPORT_UNKNOWN,
    Clock,
    CoverageJudgement,
    LLMFactory,
    PlanPoint,
    PlanQuery,
    PointVerdict,
    ResearchOutcome,
    ResearchPlan,
    ResearchRuntime,
    ResearchState,
    SearchCallable,
    _default_llm_factory,
    _gap_point_ids,
)
from app.services.research_limits import (
    DEFAULT_RESEARCH_LIMITS,
    ResearchLimits,
    StopReason,
)
from app.services.runtime_settings import research_finalizer_timeout_seconds
from app.services.trace_identity import tenant_fingerprint

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig

logger = structlog.get_logger(__name__)


def _runtime_from_config(config: RunnableConfig | Mapping[str, Any] | None) -> ResearchRuntime:
    configurable = config.get("configurable") if isinstance(config, Mapping) else None
    runtime = configurable.get("runtime") if isinstance(configurable, Mapping) else None
    if not isinstance(runtime, ResearchRuntime):
        raise RuntimeError("ResearchRuntime missing from RunnableConfig['configurable']['runtime']")
    return runtime


def _coerce_coverage_fn() -> Callable[..., list[PointVerdict]]:
    pkg = sys.modules.get("app.services.research")
    fn = getattr(pkg, "_coerce_coverage", None) if pkg is not None else None
    return fn if callable(fn) else _coerce_coverage


async def _search_batch(
    runtime: ResearchRuntime, queries: Sequence[PlanQuery]
) -> list[list[dict[str, Any]]]:
    async def _one(sub_query: str) -> list[dict[str, Any]]:
        return [dict(row) for row in await runtime.search(sub_query)]

    return list(await asyncio.gather(*(_one(item.query) for item in queries)))


def _summarize_hop_chunk(idx: int, row: Mapping[str, Any]) -> dict[str, Any]:
    """抽取单条检索切片的纯元数据摘要（不含正文，满足 ADR-0010 与纯数据状态契约）。"""

    raw_meta = row.get("metadata")
    meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
    content = str(row.get("content") or row.get("text") or "")
    score_val = row.get("rerank_score")
    if score_val is None:
        score_val = row.get("score")
    raw_start = row.get("start")
    if not isinstance(raw_start, int):
        cand_start = meta.get("char_start")
        raw_start = cand_start if isinstance(cand_start, int) else None
    raw_end = row.get("end")
    if not isinstance(raw_end, int):
        cand_end = meta.get("char_end")
        raw_end = cand_end if isinstance(cand_end, int) else None
    return {
        "rank": idx + 1,
        "chunk_id": str(row.get("chunk_id") or row.get("id") or ""),
        "document_id": str(row.get("document_id") or ""),
        "document": str(
            row.get("document_title")
            or row.get("title")
            or row.get("document")
            or row.get("document_id")
            or ""
        ),
        "heading_path": str(
            row.get("heading_path") or row.get("section") or meta.get("heading_path") or ""
        ),
        "chunk_type": str(row.get("chunk_type") or meta.get("chunk_type") or ""),
        "start": raw_start,
        "end": raw_end,
        "score": round(float(score_val), 4) if isinstance(score_val, (int, float)) else None,
        "char_len": len(content),
    }


def _coverage_snapshot(verdicts: Sequence[PointVerdict]) -> list[dict[str, Any]]:
    return [
        {
            "point_id": v.point_id,
            "status": v.status,
            "evidence_ids": list(v.evidence_ids),
            "bridge_fact": v.extracted_fact or None,
        }
        for v in verdicts
    ]


def _queries_snapshot(queries: Sequence[PlanQuery]) -> list[dict[str, Any]]:
    return [
        {
            "point_id": q.point_id,
            "query": q.query,
            "round": q.round,
            "reason": getattr(q, "reason", None),
        }
        for q in queries
    ]


# ─────────────────────────────────────────────────────────── 单步可复用判定/合成原语


async def call_judge_once(
    *,
    runtime: ResearchRuntime,
    query: str,
    tenant_id: str,
    points: Sequence[PlanPoint],
    materials: Sequence[dict[str, Any]],
    prior_verdicts: Sequence[PointVerdict] = (),
    latest_round: int = 1,
    material_rounds: Sequence[int] = (),
    round_no: int = 2,
    model_calls: int = 0,
) -> tuple[list[PointVerdict], list[PlanQuery], int]:
    """执行一次覆盖判定（供图节点 ``judge`` / ``recheck`` 与 ``judge_controlled_pool`` 共用）。"""

    next_calls = model_calls
    try:
        provider = await runtime.get_provider()
        next_calls += 1
        raw = await provider.chat_structured(
            CoverageJudgement,
            system=_judge_system(runtime.limits),
            user=build_judge_prompt(
                query=query,
                points=points,
                materials=materials,
                prior_verdicts=prior_verdicts,
                latest_round_indices=latest_round_material_indices(
                    latest_round=latest_round,
                    material_rounds=material_rounds,
                    material_count=len(materials),
                ),
                supported_indices=supported_material_indices(
                    coverage=prior_verdicts, material_count=len(materials)
                ),
            ),
        )
        verdicts = _coerce_coverage_fn()(raw, points=points, material_count=len(materials))
        queries = _bound_queries(
            _coerce_judged_queries(raw),
            points=points,
            round_no=round_no,
            limit=runtime.limits.max_followup_queries,
        )
    except Exception as exc:  # noqa: BLE001 - 统一翻成可重试的业务失败
        upstream = extract_upstream_error(exc)
        logger.warning(
            "research coverage judgement model call failed",
            tenant=tenant_fingerprint(tenant_id),
            stage="judge",
            error=type(exc).__name__,
            **(upstream.log_fields() if upstream is not None else {}),
        )
        raise AppError(
            ErrorCode.MODEL_CALL_FAILED,
            data=upstream_error_data(upstream) if upstream is not None else None,
        ) from exc
    return verdicts, queries, next_calls


async def call_finalize_once(
    *,
    runtime: ResearchRuntime,
    query: str,
    tenant_id: str,
    points: Sequence[PlanPoint],
    materials: Sequence[dict[str, Any]],
    coverage: Sequence[PointVerdict],
    tier1_count: int = 0,
    model_calls: int = 0,
) -> tuple[str | None, tuple[dict[str, Any], ...], str, str | None, int]:
    """执行一次引用块合成与四条硬校验/缺口闸（供 ``synthesize`` 节点与 ``finalize_controlled_pool`` 共用）。"""

    if not materials:
        return None, (), COMPLETENESS_MISSING, None, model_calls

    texts = {point.point_id: point.text for point in points}
    uncovered = [texts[point_id] for point_id in _gap_point_ids(coverage)]
    prompt = build_finalizer_prompt(
        query=query,
        materials=materials,
        uncovered=uncovered,
        priority_count=tier1_count,
    )
    next_calls = model_calls
    try:
        provider = await runtime.llm_factory()
        next_calls += 1
        raw = await asyncio.wait_for(
            provider.chat_structured(AnswerOut, system=FINALIZER_SYSTEM, user=prompt),
            timeout=research_finalizer_timeout_seconds(),
        )
        result = finalize_answer(raw, materials=materials, uncovered=uncovered)
    except AnswerRejected as exc:
        logger.warning(
            "research answer rejected",
            tenant=tenant_fingerprint(tenant_id),
            stage="finalize",
            reason=exc.reason,
        )
        return None, (), COMPLETENESS_MISSING, exc.reason, next_calls
    except Exception as exc:  # noqa: BLE001 - 模型调用失败：整单 50003，客户重试
        upstream = extract_upstream_error(exc)
        logger.warning(
            "research model call failed",
            tenant=tenant_fingerprint(tenant_id),
            stage="finalize",
            error=type(exc).__name__,
            **(upstream.log_fields() if upstream is not None else {}),
        )
        raise AppError(
            ErrorCode.MODEL_CALL_FAILED,
            data=upstream_error_data(upstream) if upstream is not None else None,
        ) from exc

    citations = tuple(
        {
            "text": citation.text,
            "evidence_ids": list(citation.evidence_ids),
            "status": citation.status,
        }
        for citation in result.citations
    )
    return result.answer, citations, result.evidence_state, None, next_calls


# ─────────────────────────────────────────────────────────── 7 个 LangGraph 语义节点


async def plan_node(state: ResearchState, config: RunnableConfig) -> dict[str, Any]:
    """① 规划节点：意图判定（``20033``）+ 路由 + 依赖要点 DAG + 首轮查询。"""

    runtime = _runtime_from_config(config)
    query = state["query"]
    tenant_id = state["tenant_id"]
    kb_context = state.get("kb_context")
    model_calls = state.get("model_calls", 0)

    planner_system = _planner_system(runtime.limits)
    planner_user = build_planner_prompt(query=query, kb_context=kb_context)

    async def _invoke_planner(user_prompt: str) -> Any:
        nonlocal model_calls
        try:
            provider = await runtime.get_provider()
            model_calls += 1
            return await provider.chat_structured(
                ResearchPlan,
                system=planner_system,
                user=user_prompt,
            )
        except Exception as exc:  # noqa: BLE001 - 统一翻成可重试的业务失败
            upstream = extract_upstream_error(exc)
            logger.warning(
                "research planning model call failed",
                tenant=tenant_fingerprint(tenant_id),
                stage="plan",
                error=type(exc).__name__,
                **(upstream.log_fields() if upstream is not None else {}),
            )
            raise AppError(
                ErrorCode.MODEL_CALL_FAILED,
                data=upstream_error_data(upstream) if upstream is not None else None,
            ) from exc

    raw = await _invoke_planner(planner_user)

    # 意图判定先于计划校验，且位于两段 try 之间，确保 no_content 抛 20033 而不会被吞成 50003。
    intent, reason = _plan_intent(raw)
    ensure_search_intent(intent=intent, reason=reason)

    try:
        route, points, queries = _coerce_plan(
            raw,
            max_points=runtime.limits.max_points,
            max_first_round_queries=runtime.limits.max_first_round_queries,
        )
    except Exception as first_exc:  # noqa: BLE001 - 结构不合法时允许 1 次纠错重试，仍失败再抛 50003
        logger.warning(
            "research plan output rejected",
            tenant=tenant_fingerprint(tenant_id),
            stage="plan",
            error=type(first_exc).__name__,
            reason=str(first_exc),
            retrying=model_calls < runtime.limits.max_model_calls,
        )
        if model_calls >= runtime.limits.max_model_calls:
            raise AppError(ErrorCode.MODEL_CALL_FAILED) from first_exc

        retry_prompt = (
            f"{planner_user}\n\n"
            f"【格式纠错】你上一轮输出的规划 JSON 未通过结构校验（原因：{first_exc}）。"
            f"请重新输出严格合法的 ResearchPlan JSON："
            f"1) points 必须为 1~{runtime.limits.max_points} 条非空要点；"
            f"2) queries 必须为非空列表且每条 query 的 point 编号严格在 1..len(points) 范围内"
            f'（即使 route="direct" 也须输出 1 条 point 与 1 条 point=1 的 query）。'
        )
        raw = await _invoke_planner(retry_prompt)
        intent, reason = _plan_intent(raw)
        ensure_search_intent(intent=intent, reason=reason)
        try:
            route, points, queries = _coerce_plan(
                raw,
                max_points=runtime.limits.max_points,
                max_first_round_queries=runtime.limits.max_first_round_queries,
            )
        except Exception as retry_exc:  # noqa: BLE001 - 重试仍不合法，按契约整单 50003
            logger.warning(
                "research plan retry output rejected",
                tenant=tenant_fingerprint(tenant_id),
                stage="plan",
                error=type(retry_exc).__name__,
                reason=str(retry_exc),
            )
            raise AppError(ErrorCode.MODEL_CALL_FAILED) from retry_exc

    raw_rewritten = (
        raw.get("rewritten_query")
        if isinstance(raw, Mapping)
        else getattr(raw, "rewritten_query", None)
    )
    rewritten_q = (
        raw_rewritten.strip() if isinstance(raw_rewritten, str) and raw_rewritten.strip() else None
    )
    raw_reason = raw.get("reason") if isinstance(raw, Mapping) else getattr(raw, "reason", None)
    plan_reason = raw_reason.strip() if isinstance(raw_reason, str) and raw_reason.strip() else None
    return {
        "route": route,
        "is_direct_fast_path": route == ROUTE_DIRECT and len(points) == 1,
        "rewritten_query": rewritten_q,
        "plan_reason": plan_reason,
        "points": points,
        "queries": queries,
        "model_calls": model_calls,
    }


async def direct_search_node(state: ResearchState, config: RunnableConfig) -> dict[str, Any]:
    """②-fast 单事实快路径检索节点：1 次检索后直通 ``synthesize``（全链路仅 2 次 LLM 调用）。

    当组合根注入了 ``runtime.direct_search`` 时，以 ``(原句, 规划改写句)`` 对称双路召回 +
    双路重排 ``max`` 取优（与 ``/rag/decompose`` direct 快路径同构），避免改写丢失原句关键实体。
    """

    runtime = _runtime_from_config(config)
    queries = state.get("queries", [])
    batches: Sequence[Sequence[Mapping[str, Any]]]
    if runtime.direct_search is not None and queries:
        raw_query = state["query"]
        raw_rewritten = state.get("rewritten_query")
        planned_q = raw_rewritten.strip() if isinstance(raw_rewritten, str) else ""
        rewritten = planned_q if planned_q and planned_q != raw_query.strip() else None
        batches = [await runtime.direct_search(raw_query, rewritten)]
        search_inc = 1
    else:
        batches = await _search_batch(runtime, queries)
        search_inc = len(queries)
    materials, delivered_keys, material_rounds, added = merge_batches(
        materials=state.get("materials", []),
        delivered_keys=state.get("delivered_keys", []),
        material_rounds=state.get("material_rounds", []),
        batches=batches,
        round_no=1,
    )
    hop_entries = list(state.get("hop_trace", []))
    hop_queries: list[dict[str, Any]] = []
    for q_item, rows in zip(queries, batches, strict=False):
        hop_queries.append(
            {
                "point_id": q_item.point_id,
                "query": q_item.query,
                "round": 1,
                "reason": getattr(q_item, "reason", None),
                "chunks": [_summarize_hop_chunk(i, r) for i, r in enumerate(rows)],
            }
        )
    hop_entries.append(
        {
            "step": "search",
            "round": 1,
            "route": ROUTE_DIRECT,
            "added_count": int(sum(added)),
            "queries": hop_queries,
        }
    )
    searches = state.get("searches", 0) + search_inc
    update: dict[str, Any] = {
        "materials": materials,
        "delivered_keys": delivered_keys,
        "material_rounds": material_rounds,
        "latest_round": 1,
        "searches": searches,
        "hop_trace": hop_entries,
    }

    gate = runtime.budget_stop(state.get("model_calls", 0))
    if gate is not None:
        update["stop_reason"] = gate
        return update

    if not materials:
        points = state.get("points", [])
        update["coverage"] = [PointVerdict(point_id=points[0].point_id, status=SUPPORT_NONE)]
        update["judged"] = True
        update["stop_reason"] = StopReason.NO_NEW_EVIDENCE
        return update

    update["stop_reason"] = StopReason.EVIDENCE_COMPLETE
    return update


async def initial_search_node(state: ResearchState, config: RunnableConfig) -> dict[str, Any]:
    """② 首轮并行检索节点：跨流轮转共识与重排分融合入材料池，并执行判定前阶段预算检查。"""

    runtime = _runtime_from_config(config)
    queries = state.get("queries", [])
    batches = await _search_batch(runtime, queries)
    materials, delivered_keys, material_rounds, added = merge_batches(
        materials=state.get("materials", []),
        delivered_keys=state.get("delivered_keys", []),
        material_rounds=state.get("material_rounds", []),
        batches=batches,
        round_no=1,
    )
    hop_entries = list(state.get("hop_trace", []))
    hop_entries.append(
        {
            "step": "search",
            "round": 1,
            "route": state.get("route", "parallel"),
            "added_count": int(sum(added)),
            "queries": [
                {
                    "point_id": q_item.point_id,
                    "query": q_item.query,
                    "round": 1,
                    "reason": getattr(q_item, "reason", None),
                    "chunks": [_summarize_hop_chunk(i, r) for i, r in enumerate(rows)],
                }
                for q_item, rows in zip(queries, batches, strict=False)
            ],
        }
    )
    searches = state.get("searches", 0) + len(queries)
    gate = runtime.budget_stop(state.get("model_calls", 0))
    return {
        "materials": materials,
        "delivered_keys": delivered_keys,
        "material_rounds": material_rounds,
        "latest_round": 1,
        "searches": searches,
        "hop_trace": hop_entries,
        "stop_reason": gate,
    }


async def judge_node(state: ResearchState, config: RunnableConfig) -> dict[str, Any]:
    """③ 覆盖判定节点：逐要点判定支撑 + 抽取桥接事实，无缺口或补证轮数为 0 时直通合成。"""

    runtime = _runtime_from_config(config)
    verdicts, proposed, model_calls = await call_judge_once(
        runtime=runtime,
        query=state["query"],
        tenant_id=state["tenant_id"],
        points=state.get("points", []),
        materials=state.get("materials", []),
        prior_verdicts=state.get("coverage", []),
        latest_round=state.get("latest_round", 1),
        material_rounds=state.get("material_rounds", []),
        round_no=2,
        model_calls=state.get("model_calls", 0),
    )

    stop_reason: StopReason | None = None
    gaps = list(_gap_point_ids(verdicts))
    if not gaps:
        stop_reason = StopReason.EVIDENCE_COMPLETE
    elif runtime.limits.max_followup_rounds <= 0:
        stop_reason = StopReason.MAX_ROUNDS

    hop_entries = list(state.get("hop_trace", []))
    hop_entries.append(
        {
            "step": "judge",
            "round": state.get("latest_round", 1),
            "coverage": _coverage_snapshot(verdicts),
            "gaps": gaps,
            "proposed_queries": _queries_snapshot(proposed),
        }
    )

    return {
        "coverage": verdicts,
        "judged": True,
        "proposed_queries": proposed,
        "model_calls": model_calls,
        "next_hop_round": 2,
        "hop_trace": hop_entries,
        "stop_reason": stop_reason,
    }


async def followup_node(state: ResearchState, config: RunnableConfig) -> dict[str, Any]:
    """④ 定向补证节点：已解锁依赖优先筛选、去重判空、预算检查、并行补证与缺口置 ``unknown``。"""

    runtime = _runtime_from_config(config)
    round_no = state.get("next_hop_round", 2)
    points = state.get("points", [])
    coverage = state.get("coverage", [])
    executed_queries = state.get("queries", [])
    proposed = state.get("proposed_queries", [])

    targeted = targeted_followup(
        points=points,
        coverage=coverage,
        proposed=proposed,
        round_no=round_no,
        tenant_id=state["tenant_id"],
    )
    fresh = fresh_queries(targeted, executed_queries)[: runtime.limits.max_followup_queries]
    if not fresh:
        return {"stop_reason": StopReason.DUPLICATE_QUERY}

    gate = runtime.budget_stop(state.get("model_calls", 0))
    if gate is not None:
        return {"stop_reason": gate}

    batches = await _search_batch(runtime, fresh)
    materials, delivered_keys, material_rounds, added = merge_batches(
        materials=state.get("materials", []),
        delivered_keys=state.get("delivered_keys", []),
        material_rounds=state.get("material_rounds", []),
        batches=batches,
        round_no=round_no,
    )
    next_queries = list(executed_queries) + fresh
    next_coverage = settle_after_followup(coverage, added)
    hop_entries = list(state.get("hop_trace", []))
    hop_entries.append(
        {
            "step": "followup",
            "round": round_no,
            "route": "followup",
            "added_count": int(sum(added)),
            "queries": [
                {
                    "point_id": q_item.point_id,
                    "query": q_item.query,
                    "round": round_no,
                    "reason": getattr(q_item, "reason", None),
                    "chunks": [_summarize_hop_chunk(i, r) for i, r in enumerate(rows)],
                }
                for q_item, rows in zip(fresh, batches, strict=False)
            ],
        }
    )
    update: dict[str, Any] = {
        "materials": materials,
        "delivered_keys": delivered_keys,
        "material_rounds": material_rounds,
        "latest_round": round_no,
        "queries": next_queries,
        "searches": state.get("searches", 0) + len(fresh),
        "followup_rounds": state.get("followup_rounds", 0) + 1,
        "coverage": next_coverage,
        "hop_trace": hop_entries,
    }

    if not sum(added):
        update["stop_reason"] = StopReason.NO_NEW_EVIDENCE
        return update

    gate_after = runtime.budget_stop(state.get("model_calls", 0))
    update["stop_reason"] = gate_after
    return update


async def recheck_node(state: ResearchState, config: RunnableConfig) -> dict[str, Any]:
    """⑤ 复查节点：补证捞回新材料后重评全部 ``unknown`` 要点并单调合并，决定继续补证或进入合成。"""

    runtime = _runtime_from_config(config)
    coverage = list(state.get("coverage", []))
    model_calls = state.get("model_calls", 0)
    next_round_no = state.get("next_hop_round", 2) + 1
    proposed: list[PlanQuery] = []

    if _Run._rejudge is not _DEFAULT_REJUDGE:
        # 兼容历史评测脚本（eval_t167 / eval_t168）在评测进程内对 `_Run._rejudge` 的关停/观测补丁。
        adapter = _RunRejudgeAdapter(
            query=state["query"],
            tenant_id=state["tenant_id"],
            runtime=runtime,
            points=list(state.get("points", [])),
            queries=list(state.get("queries", [])),
            materials=list(state.get("materials", [])),
            coverage=coverage,
            latest_round=state.get("latest_round", 1),
            material_rounds=list(state.get("material_rounds", [])),
            next_round_no=next_round_no,
            model_calls=model_calls,
        )
        await _Run._rejudge(adapter)  # type: ignore[arg-type]
        coverage = adapter.coverage
        proposed = adapter._next_proposed
        model_calls = adapter.model_calls
    elif any(item.status == SUPPORT_UNKNOWN for item in coverage):
        verdicts, proposed, model_calls = await call_judge_once(
            runtime=runtime,
            query=state["query"],
            tenant_id=state["tenant_id"],
            points=state.get("points", []),
            materials=state.get("materials", []),
            prior_verdicts=coverage,
            latest_round=state.get("latest_round", 1),
            material_rounds=state.get("material_rounds", []),
            round_no=next_round_no,
            model_calls=model_calls,
        )
        coverage = merge_rejudge_verdicts(coverage, verdicts)

    stop_reason: StopReason | None = None
    gaps = list(_gap_point_ids(coverage))
    if not gaps:
        stop_reason = StopReason.EVIDENCE_COMPLETE
    elif state.get("followup_rounds", 0) >= runtime.limits.max_followup_rounds:
        stop_reason = StopReason.MAX_ROUNDS

    hop_entries = list(state.get("hop_trace", []))
    hop_entries.append(
        {
            "step": "recheck",
            "round": state.get("latest_round", 2),
            "coverage": _coverage_snapshot(coverage),
            "gaps": gaps,
            "proposed_queries": _queries_snapshot(proposed),
        }
    )

    return {
        "coverage": coverage,
        "proposed_queries": proposed,
        "model_calls": model_calls,
        "next_hop_round": next_round_no,
        "hop_trace": hop_entries,
        "stop_reason": stop_reason,
    }


async def synthesize_node(state: ResearchState, config: RunnableConfig) -> dict[str, Any]:
    """⑥ 最终回答节点：Tier 1 → Tier 2 支撑优先重排 + 阶段预算终检 + 引用块合成与缺口闸。"""

    runtime = _runtime_from_config(config)
    points = state.get("points", [])
    materials = list(state.get("materials", []))
    material_rounds = list(state.get("material_rounds", []))
    coverage = list(state.get("coverage", []))
    judged = state.get("judged", False)
    is_direct = state.get("is_direct_fast_path", False)
    stop_reason = state.get("stop_reason") or StopReason.EVIDENCE_COMPLETE
    model_calls = state.get("model_calls", 0)
    tier1_count = state.get("tier1_count", 0)

    if judged and not is_direct and materials:
        materials, material_rounds, coverage, tier1_count = compact_materials_by_support(
            materials=materials,
            material_rounds=material_rounds,
            coverage=coverage,
        )

    gate = runtime.budget_stop(model_calls)
    if gate is not None:
        return {
            "materials": materials,
            "material_rounds": material_rounds,
            "coverage": coverage,
            "tier1_count": tier1_count,
            "stop_reason": gate,
        }

    answer, citations, evidence_state, rejected_reason, model_calls = await call_finalize_once(
        runtime=runtime,
        query=state["query"],
        tenant_id=state["tenant_id"],
        points=points,
        materials=materials,
        coverage=coverage,
        tier1_count=tier1_count,
        model_calls=model_calls,
    )

    if is_direct and points:
        if answer is not None:
            supported_eids: list[str] = []
            seen_eids: set[str] = set()
            for citation in citations:
                if citation.get("status") == STATUS_SUPPORTED:
                    for eid in citation.get("evidence_ids") or ():
                        if eid not in seen_eids:
                            seen_eids.add(eid)
                            supported_eids.append(eid)
            if supported_eids:
                supported_eids.sort(
                    key=lambda item: (
                        int(item[1:]) if item.startswith("E") and item[1:].isdigit() else 0
                    )
                )
                coverage = [
                    PointVerdict(
                        point_id=points[0].point_id,
                        status=SUPPORT_SUPPORTED,
                        evidence_ids=tuple(supported_eids),
                    )
                ]
                judged = True
            else:
                coverage = [PointVerdict(point_id=points[0].point_id, status=SUPPORT_NONE)]
                judged = True
                if stop_reason is StopReason.EVIDENCE_COMPLETE:
                    stop_reason = StopReason.NO_NEW_EVIDENCE
        elif not judged:
            coverage = [PointVerdict(point_id=points[0].point_id, status=SUPPORT_UNKNOWN)]
            judged = True
            if stop_reason is StopReason.EVIDENCE_COMPLETE:
                stop_reason = StopReason.NO_NEW_EVIDENCE

    return {
        "materials": materials,
        "material_rounds": material_rounds,
        "coverage": coverage,
        "judged": judged,
        "tier1_count": tier1_count,
        "model_calls": model_calls,
        "answer": answer,
        "citations": citations,
        "evidence_state": evidence_state,
        "answer_rejected_reason": rejected_reason,
        "stop_reason": stop_reason,
    }


# ─────────────────────────────────────────────────────────── 显式条件路由函数


def route_after_plan(state: ResearchState) -> Literal["direct_search", "initial_search"]:
    return "direct_search" if state.get("is_direct_fast_path") else "initial_search"


def route_after_initial_search(state: ResearchState) -> Literal["judge", "synthesize"]:
    return "synthesize" if state.get("stop_reason") is not None else "judge"


def route_after_judge(state: ResearchState) -> Literal["followup", "synthesize"]:
    return "synthesize" if state.get("stop_reason") is not None else "followup"


def route_after_followup(state: ResearchState) -> Literal["recheck", "synthesize"]:
    return "synthesize" if state.get("stop_reason") is not None else "recheck"


def route_after_recheck(state: ResearchState) -> Literal["followup", "synthesize"]:
    return "synthesize" if state.get("stop_reason") is not None else "followup"


# ─────────────────────────────────────────────────────────── 历史评测脚本兼容薄壳（_Run）


class _RunRejudgeAdapter:
    """仅当评测脚本 monkeypatch ``_Run._rejudge`` 时桥接图状态与既有脚本的只读快照协议。"""

    def __init__(
        self,
        *,
        query: str,
        tenant_id: str,
        runtime: ResearchRuntime,
        points: list[PlanPoint],
        queries: list[PlanQuery],
        materials: list[dict[str, Any]],
        coverage: list[PointVerdict],
        latest_round: int,
        material_rounds: list[int],
        next_round_no: int,
        model_calls: int,
    ) -> None:
        self.query = query
        self.tenant_id = tenant_id
        self._runtime = runtime
        self.points = points
        self.queries = queries
        self.materials = materials
        self.coverage = coverage
        self._latest_round = latest_round
        self._material_rounds = material_rounds
        self._next_round_no = next_round_no
        self._next_proposed: list[PlanQuery] = []
        self.model_calls = model_calls

    async def _judge(self, *, round_no: int = 2) -> tuple[list[PointVerdict], list[PlanQuery]]:
        verdicts, proposed, self.model_calls = await call_judge_once(
            runtime=self._runtime,
            query=self.query,
            tenant_id=self.tenant_id,
            points=self.points,
            materials=self.materials,
            prior_verdicts=self.coverage,
            latest_round=self._latest_round,
            material_rounds=self._material_rounds,
            round_no=round_no,
            model_calls=self.model_calls,
        )
        return verdicts, proposed


class _Run:
    """历史评测脚本兼容壳（``eval_t165`` / ``eval_t167`` / ``eval_t168``）。

    生产执行已全面迁入 LangGraph :func:`app.services.research.graph.build_research_graph`；
    本类仅保留既有历史评测脚本直接访问的 ``_judge`` / ``_rejudge`` / ``execute`` 接缝。
    """

    def __init__(
        self,
        *,
        query: str,
        tenant_id: str,
        search: SearchCallable,
        llm_factory: LLMFactory | None,
        sub_search_degraded: Sequence[str],
        clock: Clock,
        limits: ResearchLimits | None = None,
        kb_context: str | None = None,
        **_compat_kwargs: Any,
    ) -> None:
        self.query = query
        self.tenant_id = tenant_id
        self.search = search
        self.llm_factory = llm_factory or _default_llm_factory
        self.clock = clock
        self.kb_context: str | None = (
            kb_context.strip() or None if isinstance(kb_context, str) else None
        )
        self.limits = limits or DEFAULT_RESEARCH_LIMITS
        self._sub_search_degraded = sub_search_degraded
        self._runtime = ResearchRuntime(
            search=search,
            llm_factory=self.llm_factory,
            clock=clock,
            limits=self.limits,
            sub_search_degraded=sub_search_degraded,
        )
        self.route: str = ROUTE_PARALLEL
        self.points: list[PlanPoint] = []
        self.queries: list[PlanQuery] = []
        self.materials: list[dict[str, Any]] = []
        self.coverage: list[PointVerdict] = []
        self.model_calls = 0
        self._latest_round = 1
        self._material_rounds: list[int] = []
        self._next_round_no = 2
        self._next_proposed: list[PlanQuery] = []

    async def _judge(self, *, round_no: int = 2) -> tuple[list[PointVerdict], list[PlanQuery]]:
        verdicts, proposed, self.model_calls = await call_judge_once(
            runtime=self._runtime,
            query=self.query,
            tenant_id=self.tenant_id,
            points=self.points,
            materials=self.materials,
            prior_verdicts=self.coverage,
            latest_round=self._latest_round,
            material_rounds=self._material_rounds,
            round_no=round_no,
            model_calls=self.model_calls,
        )
        return verdicts, proposed

    async def _rejudge(self) -> None:
        if not any(item.status == SUPPORT_UNKNOWN for item in self.coverage):
            return
        verdicts, proposed = await self._judge(round_no=self._next_round_no)
        self._next_proposed = proposed
        self.coverage = merge_rejudge_verdicts(self.coverage, verdicts)

    async def execute(self) -> ResearchOutcome:
        from app.services.research.graph import run_research

        return await run_research(
            query=self.query,
            tenant_id=self.tenant_id,
            search=self.search,
            llm_factory=self.llm_factory,
            sub_search_degraded=self._sub_search_degraded,
            clock=self.clock,
            limits=self.limits,
            kb_context=self.kb_context,
        )


_DEFAULT_REJUDGE: Callable[[Any], Awaitable[None]] = _Run._rejudge
