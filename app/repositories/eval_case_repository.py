"""双轨评测逐题明细与 RAGAS 跑批主表仓储（ADR-0012）。

遵循仓库统一约定：
- 零数据库外键，删跑批/单阶段重跑由本层在同一事务内显式删除子行；
- 只 ``execute`` / ``flush``，不主动 ``commit``（由调用方事务边界收口）；
- 写入 ``detail_json`` 前强制剥离任何 ``excerpt`` / ``preview`` / 切片正文，
  守住零语料原文落库边界；
- L1 分页查询**绝不 SELECT ``detail_json``**，仅读取轻量标量列。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import math
from typing import Any

from sqlalchemy import and_, delete, distinct, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now
from app.models.eval_run_case import EvalRunCase
from app.models.ragas_eval import RagasEvalCase, RagasEvalRun

_STANDARD_SCALAR_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "case_id",
        "query",
        "type",
        "slice",
        "k",
        "hit_at_1",
        "hit_at_k",
        "full_hit_at_k",
        "reciprocal_rank",
        "recall_at_k",
        "ndcg_at_k",
        "delivered_tokens",
        "latency_ms",
        "trap_at_1",
        "trap_in_top_k",
        "degraded",
        "error",
    }
)

_RAGAS_SCALAR_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "case_id",
        "type",
        "question",
        "cp",
        "cr",
        "faithfulness",
        "answer_relevancy",
        "latency_ms",
        "error",
    }
)

_CHUNK_RAW_TEXT_KEYS: tuple[str, ...] = ("excerpt", "content", "retrieval_text")
_INSERT_BATCH_SIZE = 200


def _to_float_or_none(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(f) or math.isinf(f)) else f


def _to_int_or_none(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _strip_chunk_list(chunks: Any) -> list[dict[str, Any]]:
    if not isinstance(chunks, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for ch in chunks:
        if not isinstance(ch, Mapping):
            continue
        item = {k: v for k, v in ch.items() if k not in _CHUNK_RAW_TEXT_KEYS}
        cleaned.append(item)
    return cleaned


def strip_eval_case_detail(case: Mapping[str, Any]) -> dict[str, Any]:
    """提取标准阶梯评测单题的 ``detail_json``，强制剥离所有正文预览/excerpt。"""

    detail: dict[str, Any] = {}
    for k, v in case.items():
        if k in _STANDARD_SCALAR_KEYS or v is None:
            continue
        if k == "expected" and isinstance(v, list):
            detail[k] = [
                {sk: sv for sk, sv in sp.items() if sk != "preview"}
                for sp in v
                if isinstance(sp, Mapping)
            ]
        elif k == "returned" and isinstance(v, list):
            detail[k] = _strip_chunk_list(v)
        elif k == "decomposition" and isinstance(v, Mapping):
            decomp = dict(v)
            if isinstance(decomp.get("sub_results"), list):
                decomp["sub_results"] = [
                    {**dict(sr), "chunks": _strip_chunk_list(sr.get("chunks"))}
                    for sr in decomp["sub_results"]
                    if isinstance(sr, Mapping)
                ]
            detail[k] = decomp
        elif k == "research" and isinstance(v, Mapping):
            res = dict(v)
            if isinstance(res.get("hops"), list):
                cleaned_hops: list[dict[str, Any]] = []
                for hop in res["hops"]:
                    if not isinstance(hop, Mapping):
                        continue
                    h_copy = dict(hop)
                    if isinstance(h_copy.get("queries"), list):
                        h_copy["queries"] = [
                            {**dict(q), "chunks": _strip_chunk_list(q.get("chunks"))}
                            for q in h_copy["queries"]
                            if isinstance(q, Mapping)
                        ]
                    cleaned_hops.append(h_copy)
                res["hops"] = cleaned_hops
            detail[k] = res
        else:
            detail[k] = v
    return detail


def build_eval_case_row_values(
    run_id: str,
    stage: str,
    case: Mapping[str, Any],
    *,
    case_order: int,
    query_fallback: str = "",
) -> dict[str, Any] | None:
    """将一条标准评测 case dict 规范化为 ``eval_run_cases`` 行字典。"""

    case_id = str(case.get("id") or case.get("case_id") or "").strip()
    if not case_id:
        return None
    query_text = str(case.get("query") or query_fallback or "")
    raw_err = case.get("error")
    err_text = str(raw_err) if raw_err not in (None, "") else None
    k_val = _to_int_or_none(case.get("k"))
    return {
        "run_id": run_id,
        "stage": stage,
        "case_id": case_id,
        "case_order": int(case_order),
        "query": query_text,
        "type": str(case.get("type") or ""),
        "slice": str(case.get("slice") or ""),
        "k": k_val if k_val is not None and k_val > 0 else 5,
        "hit_at_1": _to_float_or_none(case.get("hit_at_1")),
        "hit_at_k": _to_float_or_none(case.get("hit_at_k")),
        "full_hit_at_k": _to_float_or_none(case.get("full_hit_at_k")),
        "reciprocal_rank": _to_float_or_none(case.get("reciprocal_rank")),
        "recall_at_k": _to_float_or_none(case.get("recall_at_k")),
        "ndcg_at_k": _to_float_or_none(case.get("ndcg_at_k")),
        "delivered_tokens": _to_int_or_none(case.get("delivered_tokens")),
        "latency_ms": _to_float_or_none(case.get("latency_ms")),
        "trap_at_1": bool(case.get("trap_at_1", False)),
        "trap_in_top_k": bool(case.get("trap_in_top_k", False)),
        "degraded": bool(case.get("degraded", False)),
        "error": err_text,
        "detail_json": strip_eval_case_detail(case),
        "created_at": now(),
    }


def _dedupe_row_values(
    rows: list[dict[str, Any]], key_cols: tuple[str, ...]
) -> list[dict[str, Any]]:
    deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        deduped[tuple(row[c] for c in key_cols)] = row
    return list(deduped.values())


async def replace_stage_cases(
    db: AsyncSession,
    run_id: str,
    stage: str,
    cases: Sequence[Mapping[str, Any]],
    *,
    query_map: Mapping[str, str] | None = None,
) -> int:
    """在当前事务内原子替换某次标准跑批单个阶段的全部逐题行。"""

    await db.execute(
        delete(EvalRunCase).where(
            EvalRunCase.run_id == run_id,
            EvalRunCase.stage == stage,
        )
    )
    rows: list[dict[str, Any]] = []
    for idx, case in enumerate(cases):
        if not isinstance(case, Mapping):
            continue
        cid = str(case.get("id") or case.get("case_id") or "").strip()
        q_fb = query_map.get(cid, "") if query_map and cid else ""
        row = build_eval_case_row_values(run_id, stage, case, case_order=idx, query_fallback=q_fb)
        if row is not None:
            rows.append(row)
    rows = _dedupe_row_values(rows, ("run_id", "stage", "case_id"))
    for start in range(0, len(rows), _INSERT_BATCH_SIZE):
        batch = rows[start : start + _INSERT_BATCH_SIZE]
        await db.execute(pg_insert(EvalRunCase).values(batch))
    return len(rows)


async def delete_eval_cases_for_stages(
    db: AsyncSession, run_id: str, stages: Sequence[str]
) -> int:
    """删除某次标准跑批指定阶段的逐题行（单阶段重跑用）。"""

    stage_list = [str(s) for s in stages if s]
    if not stage_list:
        return 0
    res = await db.execute(
        delete(EvalRunCase).where(
            EvalRunCase.run_id == run_id,
            EvalRunCase.stage.in_(stage_list),
        )
    )
    return int(res.rowcount or 0)  # type: ignore[attr-defined]


async def delete_eval_cases_for_run(db: AsyncSession, run_id: str) -> int:
    """删除某次标准跑批的全部逐题行（与删除 ``EvalRun`` 同事务执行）。"""

    res = await db.execute(delete(EvalRunCase).where(EvalRunCase.run_id == run_id))
    return int(res.rowcount or 0)  # type: ignore[attr-defined]


async def list_eval_case_stages(db: AsyncSession, run_id: str) -> list[str]:
    """列出 ``eval_run_cases`` 中某次跑批实际已落库的阶段名。"""

    rows = (
        await db.execute(
            select(distinct(EvalRunCase.stage))
            .where(EvalRunCase.run_id == run_id)
            .order_by(EvalRunCase.stage.asc())
        )
    ).all()
    return [str(r[0]) for r in rows if r[0]]


def serialize_eval_case_summary(row: Any) -> dict[str, Any]:
    """序列化标准阶梯评测 L1 轻量摘要行（不含 ``detail_json``）。"""

    return {
        "id": row.case_id,
        "query": row.query,
        "type": row.type,
        "slice": row.slice,
        "k": row.k,
        "hit_at_1": row.hit_at_1,
        "hit_at_k": row.hit_at_k,
        "full_hit_at_k": row.full_hit_at_k,
        "reciprocal_rank": row.reciprocal_rank,
        "recall_at_k": row.recall_at_k,
        "ndcg_at_k": row.ndcg_at_k,
        "delivered_tokens": row.delivered_tokens,
        "latency_ms": row.latency_ms,
        "trap_at_1": bool(row.trap_at_1),
        "trap_in_top_k": bool(row.trap_in_top_k),
        "degraded": bool(row.degraded),
        "error": row.error,
    }


def serialize_eval_case_full(row: EvalRunCase) -> dict[str, Any]:
    """合并 ``EvalRunCase`` 标量列与 ``detail_json``，供 L2 单题详情补全预览。"""

    base = serialize_eval_case_summary(row)
    detail = dict(row.detail_json) if isinstance(row.detail_json, Mapping) else {}
    return {**detail, **base}


async def list_eval_cases_page(
    db: AsyncSession,
    run_id: str,
    stage: str,
    *,
    page: int = 1,
    page_size: int = 20,
    q: str = "",
    case_type: str = "all",
    status: str = "all",
    sort: str = "default",
) -> dict[str, Any]:
    """L1 分页查询标准评测轻量摘要（绝不读取 ``detail_json``）。"""

    safe_page = max(1, int(page))
    safe_size = max(1, min(100, int(page_size)))
    base_where = [EvalRunCase.run_id == run_id, EvalRunCase.stage == stage]

    total = int(
        (await db.execute(select(func.count()).select_from(EvalRunCase).where(*base_where))).scalar()
        or 0
    )
    type_rows = (
        await db.execute(
            select(distinct(EvalRunCase.type))
            .where(*base_where, EvalRunCase.type != "")
            .order_by(EvalRunCase.type.asc())
        )
    ).all()
    type_options = [str(r[0]) for r in type_rows if r[0]]

    filters = list(base_where)
    if case_type and case_type != "all":
        filters.append(EvalRunCase.type == case_type)
    if status == "miss":
        filters.append(func.coalesce(EvalRunCase.hit_at_k, 1.0) <= 0.0)
    elif status == "partial":
        filters.append(
            and_(
                func.coalesce(EvalRunCase.hit_at_k, 0.0) > 0.0,
                func.coalesce(EvalRunCase.full_hit_at_k, 1.0) < 1.0,
            )
        )
    elif status == "full":
        filters.append(func.coalesce(EvalRunCase.full_hit_at_k, 0.0) >= 1.0)
    elif status == "trap":
        filters.append(or_(EvalRunCase.trap_at_1.is_(True), EvalRunCase.trap_in_top_k.is_(True)))
    elif status == "error":
        filters.append(
            or_(
                EvalRunCase.degraded.is_(True),
                and_(EvalRunCase.error.is_not(None), EvalRunCase.error != ""),
            )
        )

    kw = q.strip()
    if kw:
        pattern = f"%{_escape_like(kw)}%"
        filters.append(
            or_(
                EvalRunCase.case_id.ilike(pattern, escape="\\"),
                EvalRunCase.query.ilike(pattern, escape="\\"),
                EvalRunCase.type.ilike(pattern, escape="\\"),
                EvalRunCase.slice.ilike(pattern, escape="\\"),
            )
        )

    filtered_total = int(
        (await db.execute(select(func.count()).select_from(EvalRunCase).where(*filters))).scalar()
        or 0
    )

    order_by: tuple[Any, ...]
    if sort == "rr_asc":
        order_by = (EvalRunCase.reciprocal_rank.asc().nulls_last(), EvalRunCase.case_order.asc())
    elif sort == "hit_asc":
        order_by = (EvalRunCase.hit_at_k.asc().nulls_last(), EvalRunCase.case_order.asc())
    elif sort == "ndcg_asc":
        order_by = (EvalRunCase.ndcg_at_k.asc().nulls_last(), EvalRunCase.case_order.asc())
    elif sort == "latency_desc":
        order_by = (EvalRunCase.latency_ms.desc().nulls_last(), EvalRunCase.case_order.asc())
    elif sort == "tokens_desc":
        order_by = (EvalRunCase.delivered_tokens.desc().nulls_last(), EvalRunCase.case_order.asc())
    else:
        order_by = (EvalRunCase.case_order.asc(), EvalRunCase.case_id.asc())

    stmt = (
        select(
            EvalRunCase.case_id,
            EvalRunCase.query,
            EvalRunCase.type,
            EvalRunCase.slice,
            EvalRunCase.k,
            EvalRunCase.hit_at_1,
            EvalRunCase.hit_at_k,
            EvalRunCase.full_hit_at_k,
            EvalRunCase.reciprocal_rank,
            EvalRunCase.recall_at_k,
            EvalRunCase.ndcg_at_k,
            EvalRunCase.delivered_tokens,
            EvalRunCase.latency_ms,
            EvalRunCase.trap_at_1,
            EvalRunCase.trap_in_top_k,
            EvalRunCase.degraded,
            EvalRunCase.error,
        )
        .where(*filters)
        .order_by(*order_by)
        .offset((safe_page - 1) * safe_size)
        .limit(safe_size)
    )
    rows = (await db.execute(stmt)).all()
    return {
        "items": [serialize_eval_case_summary(r) for r in rows],
        "total": total,
        "filtered_total": filtered_total,
        "page": safe_page,
        "page_size": safe_size,
        "type_options": type_options,
    }


async def get_eval_case_detail(
    db: AsyncSession, run_id: str, stage: str, case_id: str
) -> EvalRunCase | None:
    """L2 查询单道标准评测题的完整记录（含 ``detail_json``）。"""

    stmt = select(EvalRunCase).where(
        EvalRunCase.run_id == run_id,
        EvalRunCase.stage == stage,
        EvalRunCase.case_id == case_id,
    )
    return (await db.execute(stmt)).scalars().first()


async def list_cross_stage_scores(
    db: AsyncSession,
    run_id: str,
    case_id: str,
    *,
    planned_stages: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """查询单道题在所有阶段的轻量分数行（含 ``executed`` 标志，不读 ``detail_json``）。"""

    stmt = (
        select(
            EvalRunCase.stage,
            EvalRunCase.hit_at_1,
            EvalRunCase.hit_at_k,
            EvalRunCase.full_hit_at_k,
            EvalRunCase.reciprocal_rank,
            EvalRunCase.ndcg_at_k,
            EvalRunCase.delivered_tokens,
            EvalRunCase.latency_ms,
            EvalRunCase.error,
        )
        .where(EvalRunCase.run_id == run_id, EvalRunCase.case_id == case_id)
        .order_by(EvalRunCase.stage.asc())
    )
    rows = (await db.execute(stmt)).all()
    by_stage = {str(r.stage): r for r in rows}

    ordered: list[str] = []
    for st in planned_stages or ():
        s_str = str(st)
        if s_str and s_str not in ordered:
            ordered.append(s_str)
    for st in by_stage:
        if st not in ordered:
            ordered.append(st)

    result: list[dict[str, Any]] = []
    for st in ordered:
        r = by_stage.get(st)
        if r is None:
            result.append(
                {
                    "stage": st,
                    "executed": False,
                    "hit_at_1": None,
                    "hit_at_k": None,
                    "full_hit_at_k": None,
                    "reciprocal_rank": None,
                    "ndcg_at_k": None,
                    "delivered_tokens": None,
                    "latency_ms": None,
                    "error": None,
                }
            )
        else:
            result.append(
                {
                    "stage": st,
                    "executed": True,
                    "hit_at_1": r.hit_at_1,
                    "hit_at_k": r.hit_at_k,
                    "full_hit_at_k": r.full_hit_at_k,
                    "reciprocal_rank": r.reciprocal_rank,
                    "ndcg_at_k": r.ndcg_at_k,
                    "delivered_tokens": r.delivered_tokens,
                    "latency_ms": r.latency_ms,
                    "error": r.error,
                }
            )
    return result


async def load_stage_cases_for_compare(
    db: AsyncSession, run_id: str
) -> dict[str, list[dict[str, Any]]]:
    """为双 Run 配对显著性对比读取轻量逐题指标（绝不读取 ``detail_json``）。"""

    stmt = (
        select(
            EvalRunCase.stage,
            EvalRunCase.case_id,
            EvalRunCase.type,
            EvalRunCase.slice,
            EvalRunCase.k,
            EvalRunCase.hit_at_1,
            EvalRunCase.hit_at_k,
            EvalRunCase.full_hit_at_k,
            EvalRunCase.reciprocal_rank,
            EvalRunCase.recall_at_k,
            EvalRunCase.ndcg_at_k,
            EvalRunCase.delivered_tokens,
            EvalRunCase.latency_ms,
            EvalRunCase.trap_at_1,
            EvalRunCase.trap_in_top_k,
            EvalRunCase.degraded,
            EvalRunCase.error,
        )
        .where(EvalRunCase.run_id == run_id)
        .order_by(EvalRunCase.stage.asc(), EvalRunCase.case_order.asc(), EvalRunCase.case_id.asc())
    )
    rows = (await db.execute(stmt)).all()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        grouped.setdefault(str(r.stage), []).append(
            {
                "id": r.case_id,
                "type": r.type,
                "slice": r.slice,
                "k": r.k,
                "hit_at_1": r.hit_at_1,
                "hit_at_k": r.hit_at_k,
                "full_hit_at_k": r.full_hit_at_k,
                "reciprocal_rank": r.reciprocal_rank,
                "recall_at_k": r.recall_at_k,
                "ndcg_at_k": r.ndcg_at_k,
                "delivered_tokens": r.delivered_tokens,
                "latency_ms": r.latency_ms,
                "trap_at_1": bool(r.trap_at_1),
                "trap_in_top_k": bool(r.trap_in_top_k),
                "degraded": bool(r.degraded),
                "error": r.error,
            }
        )
    return grouped


# ──────────────────────────────────────────────── RAGAS 语义评测仓储


def strip_ragas_case_detail(case: Mapping[str, Any]) -> dict[str, Any]:
    """提取 RAGAS 单题 ``detail_json``，强制剥离任何检索切片正文。"""

    detail: dict[str, Any] = {}
    for k, v in case.items():
        if k in _RAGAS_SCALAR_KEYS or v is None:
            continue
        if k == "retrieved_chunks" and isinstance(v, list):
            detail[k] = _strip_chunk_list(v)
        elif k == "retrieval_trace" and isinstance(v, Mapping):
            tr = dict(v)
            if isinstance(tr.get("sub_results"), list):
                tr["sub_results"] = [
                    {**dict(sr), "chunks": _strip_chunk_list(sr.get("chunks"))}
                    for sr in tr["sub_results"]
                    if isinstance(sr, Mapping)
                ]
            if isinstance(tr.get("hops"), list):
                cleaned_hops: list[dict[str, Any]] = []
                for hop in tr["hops"]:
                    if not isinstance(hop, Mapping):
                        continue
                    h_copy = dict(hop)
                    if isinstance(h_copy.get("queries"), list):
                        h_copy["queries"] = [
                            {**dict(q), "chunks": _strip_chunk_list(q.get("chunks"))}
                            for q in h_copy["queries"]
                            if isinstance(q, Mapping)
                        ]
                    cleaned_hops.append(h_copy)
                tr["hops"] = cleaned_hops
            detail[k] = tr
        else:
            detail[k] = v
    return detail


def _ragas_latency_ms(case: Mapping[str, Any]) -> float | None:
    direct = _to_float_or_none(case.get("latency_ms"))
    if direct is not None:
        return direct
    trace = case.get("retrieval_trace")
    if isinstance(trace, Mapping):
        return _to_float_or_none(trace.get("latency_ms"))
    return None


def build_ragas_case_row_values(
    run_id: str,
    endpoint: str,
    case: Mapping[str, Any],
    *,
    case_order: int,
) -> dict[str, Any] | None:
    """将一条 RAGAS case dict 规范化为 ``ragas_eval_cases`` 行字典。"""

    case_id = str(case.get("id") or case.get("case_id") or "").strip()
    if not case_id:
        return None
    cp = _to_float_or_none(case.get("cp"))
    cr = _to_float_or_none(case.get("cr"))
    faith = _to_float_or_none(case.get("faithfulness"))
    rel = _to_float_or_none(case.get("answer_relevancy"))
    scored_vals = [v for v in (cp, cr, faith, rel) if v is not None]
    min_score = min(scored_vals) if scored_vals else None
    avg_score = (sum(scored_vals) / len(scored_vals)) if scored_vals else None
    raw_err = case.get("error")
    err_text = str(raw_err) if raw_err not in (None, "") else None
    return {
        "run_id": run_id,
        "endpoint": endpoint,
        "case_id": case_id,
        "case_order": int(case_order),
        "type": str(case.get("type") or ""),
        "question": str(case.get("question") or ""),
        "cp": cp,
        "cr": cr,
        "faithfulness": faith,
        "answer_relevancy": rel,
        "min_score": min_score,
        "avg_score": avg_score,
        "latency_ms": _ragas_latency_ms(case),
        "error": err_text,
        "detail_json": strip_ragas_case_detail(case),
        "created_at": now(),
    }


def compact_endpoints_summary(
    endpoints_detail: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """把 ``endpoints_detail`` 压缩为不含 ``cases`` 的 ``endpoints_summary`` 列表。"""

    if not endpoints_detail:
        return []
    out: list[dict[str, Any]] = []
    for entry in endpoints_detail:
        if not isinstance(entry, Mapping):
            continue
        ep = str(entry.get("endpoint") or "").strip()
        if not ep:
            continue
        ep_sum = dict(entry.get("summary") or {}) if isinstance(entry.get("summary"), Mapping) else {}
        raw_cases = entry.get("cases")
        case_count = (
            len(raw_cases)
            if isinstance(raw_cases, list)
            else int(entry.get("case_count") or ep_sum.get("count") or 0)
        )
        out.append(
            {
                "endpoint": ep,
                "summary": ep_sum,
                "case_count": case_count,
            }
        )
    return out


async def upsert_ragas_run(
    db: AsyncSession,
    run_id: str,
    *,
    status: str | None = None,
    judge_model: str | None = None,
    error: str | None = None,
    clear_error: bool = False,
    tenant_id: str | None = None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    dataset_fingerprint: str | None = None,
    query_variant: str | None = None,
    endpoints: Sequence[str] | None = None,
    progress: Mapping[str, Any] | None = None,
    summary: Mapping[str, Any] | None = None,
    endpoints_summary: Sequence[Mapping[str, Any]] | None = None,
    report_markdown: str | None = None,
    created_at: datetime | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> RagasEvalRun:
    """幂等创建或更新一条 ``ragas_eval_runs`` 记录（不 commit）。"""

    row = await db.get(RagasEvalRun, run_id)
    if row is None:
        row = RagasEvalRun(
            run_id=run_id,
            status=status or "queued",
            judge_model=judge_model,
            error=None if clear_error else error,
            tenant_id=tenant_id,
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            dataset_fingerprint=dataset_fingerprint,
            query_variant=query_variant,
            endpoints=list(endpoints) if endpoints is not None else [],
            progress=dict(progress) if progress is not None else None,
            summary=dict(summary) if summary is not None else None,
            endpoints_summary=[dict(e) for e in endpoints_summary]
            if endpoints_summary is not None
            else [],
            report_markdown=report_markdown,
            created_at=created_at or now(),
            started_at=started_at,
            finished_at=finished_at,
        )
        db.add(row)
        await db.flush()
        return row

    if status is not None:
        row.status = status
    if judge_model is not None:
        row.judge_model = judge_model
    if clear_error:
        row.error = None
    elif error is not None:
        row.error = error
    if tenant_id is not None:
        row.tenant_id = tenant_id
    if dataset_id is not None:
        row.dataset_id = dataset_id
    if dataset_version is not None:
        row.dataset_version = dataset_version
    if dataset_fingerprint is not None:
        row.dataset_fingerprint = dataset_fingerprint
    if query_variant is not None:
        row.query_variant = query_variant
    if endpoints is not None:
        row.endpoints = list(endpoints)
    if progress is not None:
        row.progress = dict(progress)
    if summary is not None:
        row.summary = dict(summary)
    if endpoints_summary is not None:
        row.endpoints_summary = [dict(e) for e in endpoints_summary]
    if report_markdown is not None:
        row.report_markdown = report_markdown
    if started_at is not None:
        row.started_at = started_at
    if finished_at is not None:
        row.finished_at = finished_at
    await db.flush()
    return row


async def upsert_ragas_cases_batch(
    db: AsyncSession,
    run_id: str,
    endpoint: str,
    cases: Sequence[tuple[int, Mapping[str, Any]]],
) -> int:
    """增量 upsert 多条 RAGAS 逐题明细（支持每题完成后即时落库）。"""

    rows: list[dict[str, Any]] = []
    for order_idx, case in cases:
        if not isinstance(case, Mapping):
            continue
        row = build_ragas_case_row_values(run_id, endpoint, case, case_order=order_idx)
        if row is not None:
            rows.append(row)
    rows = _dedupe_row_values(rows, ("run_id", "endpoint", "case_id"))
    for start in range(0, len(rows), _INSERT_BATCH_SIZE):
        batch = rows[start : start + _INSERT_BATCH_SIZE]
        ins = pg_insert(RagasEvalCase).values(batch)
        stmt = ins.on_conflict_do_update(
            index_elements=["run_id", "endpoint", "case_id"],
            set_={
                "case_order": ins.excluded.case_order,
                "type": ins.excluded.type,
                "question": ins.excluded.question,
                "cp": ins.excluded.cp,
                "cr": ins.excluded.cr,
                "faithfulness": ins.excluded.faithfulness,
                "answer_relevancy": ins.excluded.answer_relevancy,
                "min_score": ins.excluded.min_score,
                "avg_score": ins.excluded.avg_score,
                "latency_ms": ins.excluded.latency_ms,
                "error": ins.excluded.error,
                "detail_json": ins.excluded.detail_json,
            },
        )
        await db.execute(stmt)
    return len(rows)


async def replace_ragas_endpoint_cases(
    db: AsyncSession,
    run_id: str,
    endpoint: str,
    cases: Sequence[Mapping[str, Any]],
) -> int:
    """原子替换某次 RAGAS 跑批单个接口的全部逐题行（回填 / 终态写入用）。"""

    await db.execute(
        delete(RagasEvalCase).where(
            RagasEvalCase.run_id == run_id,
            RagasEvalCase.endpoint == endpoint,
        )
    )
    rows: list[dict[str, Any]] = []
    for idx, case in enumerate(cases):
        if not isinstance(case, Mapping):
            continue
        row = build_ragas_case_row_values(run_id, endpoint, case, case_order=idx)
        if row is not None:
            rows.append(row)
    rows = _dedupe_row_values(rows, ("run_id", "endpoint", "case_id"))
    for start in range(0, len(rows), _INSERT_BATCH_SIZE):
        batch = rows[start : start + _INSERT_BATCH_SIZE]
        await db.execute(pg_insert(RagasEvalCase).values(batch))
    return len(rows)


async def list_ragas_runs_light(db: AsyncSession, *, limit: int = 10) -> list[Any]:
    """轻量读取最近若干次 RAGAS 跑批（绝不读取 ``report_markdown`` 与 ``ragas_eval_cases``）。"""

    stmt = (
        select(
            RagasEvalRun.run_id,
            RagasEvalRun.status,
            RagasEvalRun.judge_model,
            RagasEvalRun.error,
            RagasEvalRun.progress,
            RagasEvalRun.summary,
            RagasEvalRun.dataset_id,
            RagasEvalRun.dataset_version,
            RagasEvalRun.dataset_fingerprint,
            RagasEvalRun.query_variant,
            RagasEvalRun.endpoints,
            RagasEvalRun.endpoints_summary,
            and_(
                RagasEvalRun.report_markdown.is_not(None),
                RagasEvalRun.report_markdown != "",
            ).label("has_report"),
        )
        .order_by(RagasEvalRun.run_id.desc())
        .limit(max(1, min(100, int(limit))))
    )
    return list((await db.execute(stmt)).all())


async def get_ragas_run(db: AsyncSession, run_id: str) -> RagasEvalRun | None:
    return await db.get(RagasEvalRun, run_id)


async def delete_ragas_run_and_cases(db: AsyncSession, run_id: str) -> int:
    """在同一事务内显式删除 RAGAS 逐题明细与主表记录。"""

    await db.execute(delete(RagasEvalCase).where(RagasEvalCase.run_id == run_id))
    res = await db.execute(delete(RagasEvalRun).where(RagasEvalRun.run_id == run_id))
    return int(res.rowcount or 0)  # type: ignore[attr-defined]


async def list_ragas_case_endpoints(db: AsyncSession, run_id: str) -> list[str]:
    """列出 ``ragas_eval_cases`` 中某次跑批实际已落库的接口名。"""

    rows = (
        await db.execute(
            select(distinct(RagasEvalCase.endpoint)).where(RagasEvalCase.run_id == run_id)
        )
    ).all()
    return [str(r[0]) for r in rows if r[0]]


def serialize_ragas_case_summary(row: Any) -> dict[str, Any]:
    """序列化 RAGAS L1 轻量摘要行（不含 ``detail_json``）。"""

    return {
        "id": row.case_id,
        "type": row.type,
        "question": row.question,
        "cp": row.cp,
        "cr": row.cr,
        "faithfulness": row.faithfulness,
        "answer_relevancy": row.answer_relevancy,
        "latency_ms": row.latency_ms,
        "error": row.error,
    }


def serialize_ragas_case_full(row: RagasEvalCase) -> dict[str, Any]:
    """合并 ``RagasEvalCase`` 标量列与 ``detail_json``。"""

    base = serialize_ragas_case_summary(row)
    detail = dict(row.detail_json) if isinstance(row.detail_json, Mapping) else {}
    return {**detail, **base}


async def list_ragas_cases_page(
    db: AsyncSession,
    run_id: str,
    endpoint: str,
    *,
    page: int = 1,
    page_size: int = 20,
    q: str = "",
    case_type: str = "all",
    score: str = "all",
    sort: str = "default",
) -> dict[str, Any]:
    """L1 分页查询 RAGAS 轻量摘要（绝不读取 ``detail_json``；``q`` 仅匹配轻量列）。"""

    safe_page = max(1, int(page))
    safe_size = max(1, min(100, int(page_size)))
    base_where = [RagasEvalCase.run_id == run_id, RagasEvalCase.endpoint == endpoint]

    total = int(
        (
            await db.execute(select(func.count()).select_from(RagasEvalCase).where(*base_where))
        ).scalar()
        or 0
    )
    type_rows = (
        await db.execute(
            select(distinct(RagasEvalCase.type))
            .where(*base_where, RagasEvalCase.type != "")
            .order_by(RagasEvalCase.type.asc())
        )
    ).all()
    type_options = [str(r[0]) for r in type_rows if r[0]]

    filters = list(base_where)
    if case_type and case_type != "all":
        filters.append(RagasEvalCase.type == case_type)
    if score == "error":
        filters.append(and_(RagasEvalCase.error.is_not(None), RagasEvalCase.error != ""))
    elif score == "low":
        filters.append(and_(RagasEvalCase.min_score.is_not(None), RagasEvalCase.min_score < 0.6))
    elif score == "high":
        filters.append(and_(RagasEvalCase.avg_score.is_not(None), RagasEvalCase.avg_score >= 0.8))

    kw = q.strip()
    if kw:
        pattern = f"%{_escape_like(kw)}%"
        filters.append(
            or_(
                RagasEvalCase.case_id.ilike(pattern, escape="\\"),
                RagasEvalCase.type.ilike(pattern, escape="\\"),
                RagasEvalCase.question.ilike(pattern, escape="\\"),
            )
        )

    filtered_total = int(
        (await db.execute(select(func.count()).select_from(RagasEvalCase).where(*filters))).scalar()
        or 0
    )

    order_by: tuple[Any, ...]
    if sort == "cp_asc":
        order_by = (RagasEvalCase.cp.asc().nulls_last(), RagasEvalCase.case_order.asc())
    elif sort == "cr_asc":
        order_by = (RagasEvalCase.cr.asc().nulls_last(), RagasEvalCase.case_order.asc())
    elif sort == "faith_asc":
        order_by = (RagasEvalCase.faithfulness.asc().nulls_last(), RagasEvalCase.case_order.asc())
    elif sort == "rel_asc":
        order_by = (
            RagasEvalCase.answer_relevancy.asc().nulls_last(),
            RagasEvalCase.case_order.asc(),
        )
    else:
        order_by = (RagasEvalCase.case_order.asc(), RagasEvalCase.case_id.asc())

    stmt = (
        select(
            RagasEvalCase.case_id,
            RagasEvalCase.type,
            RagasEvalCase.question,
            RagasEvalCase.cp,
            RagasEvalCase.cr,
            RagasEvalCase.faithfulness,
            RagasEvalCase.answer_relevancy,
            RagasEvalCase.latency_ms,
            RagasEvalCase.error,
        )
        .where(*filters)
        .order_by(*order_by)
        .offset((safe_page - 1) * safe_size)
        .limit(safe_size)
    )
    rows = (await db.execute(stmt)).all()
    return {
        "items": [serialize_ragas_case_summary(r) for r in rows],
        "total": total,
        "filtered_total": filtered_total,
        "page": safe_page,
        "page_size": safe_size,
        "type_options": type_options,
    }


async def get_ragas_case_detail(
    db: AsyncSession, run_id: str, endpoint: str, case_id: str
) -> RagasEvalCase | None:
    """L2 查询单道 RAGAS 题目的完整记录（含 ``detail_json``）。"""

    stmt = select(RagasEvalCase).where(
        RagasEvalCase.run_id == run_id,
        RagasEvalCase.endpoint == endpoint,
        RagasEvalCase.case_id == case_id,
    )
    return (await db.execute(stmt)).scalars().first()


async def list_cross_endpoint_scores(
    db: AsyncSession,
    run_id: str,
    case_id: str,
    *,
    planned_endpoints: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """查询单道 RAGAS 题在各接口下的轻量分数行（含 ``executed`` 标志）。"""

    stmt = select(
        RagasEvalCase.endpoint,
        RagasEvalCase.cp,
        RagasEvalCase.cr,
        RagasEvalCase.faithfulness,
        RagasEvalCase.answer_relevancy,
        RagasEvalCase.latency_ms,
        RagasEvalCase.error,
    ).where(RagasEvalCase.run_id == run_id, RagasEvalCase.case_id == case_id)
    rows = (await db.execute(stmt)).all()
    by_ep = {str(r.endpoint): r for r in rows}

    ordered: list[str] = []
    for ep in planned_endpoints or ():
        e_str = str(ep)
        if e_str and e_str not in ordered:
            ordered.append(e_str)
    for ep in by_ep:
        if ep not in ordered:
            ordered.append(ep)

    result: list[dict[str, Any]] = []
    for ep in ordered:
        r = by_ep.get(ep)
        if r is None:
            result.append(
                {
                    "endpoint": ep,
                    "executed": False,
                    "cp": None,
                    "cr": None,
                    "faithfulness": None,
                    "answer_relevancy": None,
                    "latency_ms": None,
                    "error": None,
                }
            )
        else:
            result.append(
                {
                    "endpoint": ep,
                    "executed": True,
                    "cp": r.cp,
                    "cr": r.cr,
                    "faithfulness": r.faithfulness,
                    "answer_relevancy": r.answer_relevancy,
                    "latency_ms": r.latency_ms,
                    "error": r.error,
                }
            )
    return result


async def list_all_ragas_cases_grouped(
    db: AsyncSession, run_id: str
) -> dict[str, list[dict[str, Any]]]:
    """仅用于 ``?include_cases=true`` 兼容开关或按需全量报告渲染。"""

    stmt = (
        select(RagasEvalCase)
        .where(RagasEvalCase.run_id == run_id)
        .order_by(RagasEvalCase.endpoint.asc(), RagasEvalCase.case_order.asc())
    )
    rows = (await db.execute(stmt)).scalars().all()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row.endpoint), []).append(serialize_ragas_case_full(row))
    return grouped


def collect_ragas_chunk_ids(case_obj: Mapping[str, Any]) -> list[str]:
    """收集单条 RAGAS 题目涉及的所有唯一 ``chunk_id``（用于 L2 内联回表）。"""

    seen: set[str] = set()
    ordered: list[str] = []

    def _add(raw: Any) -> None:
        if not raw:
            return
        cid = str(raw).strip()
        if cid and cid not in seen:
            seen.add(cid)
            ordered.append(cid)

    for ch in case_obj.get("retrieved_chunks") or []:
        if isinstance(ch, Mapping):
            _add(ch.get("chunk_id"))
    trace = case_obj.get("retrieval_trace")
    if isinstance(trace, Mapping):
        for sr in trace.get("sub_results") or []:
            if isinstance(sr, Mapping):
                for ch in sr.get("chunks") or []:
                    if isinstance(ch, Mapping):
                        _add(ch.get("chunk_id"))
        for hop in trace.get("hops") or []:
            if isinstance(hop, Mapping):
                for q_entry in hop.get("queries") or []:
                    if isinstance(q_entry, Mapping):
                        for ch in q_entry.get("chunks") or []:
                            if isinstance(ch, Mapping):
                                _add(ch.get("chunk_id"))
    return ordered
