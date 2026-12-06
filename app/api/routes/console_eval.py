"""控制面双轨评测接口（标准阶梯评测 ``/console/eval/runs`` 与 RAGAS 语义评测 ``/console/eval/side-evidence``）。

遵循 ADR-0012：
- 所有跑批状态、汇总、Markdown 报告与逐题明细均持久化于 PostgreSQL
  （``eval_runs`` / ``eval_run_cases`` / ``ragas_eval_runs`` / ``ragas_eval_cases``），
  在线读写接口不再读写磁盘 ``results.json`` / ``status.json`` / ``report.md``；
- 明细接口统一采用三层渐进式读取：L0 总览与轮询 → L1 轻量分页摘要（不查 ``detail_json``）→
  L2/L3 单题展开与题内切视角按需加载；
- 语料与切片正文片段（``excerpt``）永不落库，仅在 L2 读时动态截取/回表；
- 既有 ``/console/eval/side-evidence/*`` 路径与 ``run-side-evidence`` 任务名保留作历史兼容标识。
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, Path as PathParam, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.api.console_deps import get_console_admin, require_console_admin_write
from app.core.config import settings
from app.core.console_auth import ConsoleIdentity
from app.core.exceptions import AppError, ErrorCode
from app.db.async_session import get_async_db, get_async_transaction
from app.db.base import now
from app.db.session_factory import async_session_factory
from app.db.transaction import AsyncTransaction, async_commit_now, async_transaction
from app.eval.budget import estimate_ladder_budget, estimate_suite_r_budget
from app.eval.compare import compare_runs, render_run_report
from app.eval.corpus_reader import load_corpus_docs_for_case, slice_text_excerpt
from app.eval.dataset import (
    bump_dataset_version,
    compute_corpus_hash,
    compute_dataset_fingerprint,
    load_corpus,
    validate_dataset,
)
from app.eval.feedback_export import export_low_score_feedback_draft
from app.eval.ladder import parse_stage_selection
from app.eval.registry import (
    DEFAULT_BUILTIN_DATASET_ID,
    BuiltinDatasetSpec,
    get_builtin_dataset,
    list_builtin_datasets,
)
from app.eval.runner import get_stage_spec
from app.models.eval_dataset import EvalDataset
from app.models.eval_run import EvalRun, EvalRunStatus, EvalRunType
from app.repositories.eval_case_repository import (
    collect_ragas_chunk_ids,
    delete_eval_cases_for_run,
    delete_eval_cases_for_stages,
    delete_ragas_run_and_cases,
    get_eval_case_detail,
    get_ragas_case_detail,
    get_ragas_run,
    list_all_ragas_cases_grouped,
    list_cross_endpoint_scores,
    list_cross_stage_scores,
    list_eval_case_stages,
    list_eval_cases_page,
    list_ragas_case_endpoints,
    list_ragas_cases_page,
    list_ragas_runs_light,
    load_stage_cases_for_compare,
    serialize_eval_case_full,
    serialize_ragas_case_full,
    upsert_ragas_run,
)
from app.schemas.common import ApiResponse, ok
from app.services.eval_dispatch import (
    cancel_eval_run as cancel_dispatched_eval_run,
    enqueue_eval_run,
)
from app.services.eval_manifest import REPO_ROOT
from app.services.side_evidence import (
    RAGAS_ENDPOINTS,
    CaseResult,
    build_report as build_side_evidence_report,
    normalize_ragas_endpoints,
)
from app.services.side_evidence_dispatch import enqueue_side_evidence
from app.services.side_evidence_run import new_run_id

router = APIRouter(prefix="/console", tags=["console"])
logger = structlog.get_logger(__name__)

#: 服务自己生成的 RAGAS run_id 形状（``YYYYMMDDTHHMMSSZ``）。
_RUN_ID = re.compile(r"^\d{8}T\d{6}Z$")

#: 历史磁盘产物目录常量（仅保留给 ``python -m app.eval backfill-db`` 与兼容引用；在线接口不读盘）。
RUNS_ROOT = REPO_ROOT / "eval" / "runs" / "side-evidence"


class RagasTriggerRequest(BaseModel):
    """RAGAS 语义评测触发参数（全部可选，保持无 body 调用向后兼容）。"""

    dataset_id: str = Field("ragas-complex-v1", min_length=1, max_length=64)
    query_variant: str = Field("rewrite", pattern="^(direct|rewrite)$")
    endpoints: list[str] | None = Field(
        default=None,
        description="多选对比接口列表（retrieve/rewrite/decompose/research）；缺省回退 query_variant",
    )
    limit: int | None = Field(None, ge=1, le=200)


@router.post(
    "/eval/side-evidence",
    response_model=ApiResponse[dict],
    summary="触发一次 RAGAS 四维语义评测跑批（支持多接口横向对比）",
)
async def trigger_side_evidence(
    identity: ConsoleIdentity = Depends(get_console_admin),
    limit: int | None = None,
    body: RagasTriggerRequest | None = Body(default=None),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    """创建 ``queued`` 状态的 ``ragas_eval_runs`` 记录并投递 Hatchet 异步任务。"""

    req = body if isinstance(body, RagasTriggerRequest) else None
    dataset_id = req.dataset_id if req is not None else "ragas-complex-v1"
    query_variant = req.query_variant if req is not None else "rewrite"
    raw_endpoints = req.endpoints if req is not None else None
    if raw_endpoints is not None:
        allowed = set(RAGAS_ENDPOINTS) | {"direct"}
        invalid = [ep for ep in raw_endpoints if str(ep or "").strip().lower() not in allowed]
        if invalid:
            raise AppError(
                ErrorCode.PARAM_ERROR,
                f"不支持的 RAGAS 评测接口: {', '.join(invalid)}（可选: {', '.join(RAGAS_ENDPOINTS)}）",
            )
    endpoints = normalize_ragas_endpoints(endpoints=raw_endpoints, query_variant=query_variant)
    effective_variant = (
        "direct"
        if endpoints == ["retrieve"]
        else ("rewrite" if endpoints == ["rewrite"] else ",".join(endpoints))
    )
    effective_limit = req.limit if (req is not None and req.limit is not None) else limit
    run_id = new_run_id()

    await upsert_ragas_run(
        db,
        run_id,
        status="queued",
        clear_error=True,
        judge_model=None,
        tenant_id=settings.DEV_TENANT_ID,
        progress={"done": 0, "total": 0, "current_endpoint": endpoints[0] if endpoints else None},
        dataset_id=dataset_id,
        query_variant=effective_variant,
        endpoints=endpoints,
    )
    await async_commit_now(db)
    await enqueue_side_evidence(
        run_id=run_id,
        out_dir=None,
        limit=effective_limit,
        tenant_id=settings.DEV_TENANT_ID,
        dataset_id=dataset_id,
        query_variant=effective_variant,
        endpoints=endpoints,
    )
    return ok(
        {
            "run_id": run_id,
            "status": "queued",
            "dataset_id": dataset_id,
            "query_variant": effective_variant,
            "endpoints": endpoints,
            "note": "RAGAS 语义评测为非阻断体检；状态与明细实时持久化于 PostgreSQL（Worker 繁忙时先排队）",
        }
    )


def _queued(run_id: str) -> ApiResponse[dict]:
    """「还没有结论」的统一答复：形状与有结论时**完全一致**，只是值都是空的。"""

    return ok(
        {
            "run_id": run_id,
            "status": "queued",
            "judge_model": None,
            "error": None,
            "summary": None,
            "has_report": False,
            "report_path": None,
            "progress": None,
            "dataset_id": None,
            "dataset_version": None,
            "dataset_fingerprint": None,
            "query_variant": None,
            "endpoints": [],
            "endpoints_detail": [],
            "cases": [],
        }
    )


async def _fetch_chunk_excerpts_by_ids(
    db: AsyncSession, chunk_ids: list[str], *, max_len: int = 600
) -> dict[str, str]:
    """按 ``chunk_id`` 批量从 ``chunks`` 表回表截取正文预览（不落库、不写 JSON）。"""

    if not chunk_ids:
        return {}
    from app.models.chunk import Chunk

    excerpts: dict[str, str] = {}
    rows = (await db.execute(select(Chunk.id, Chunk.content).where(Chunk.id.in_(chunk_ids)))).all()
    for cid, content in rows:
        text = str(content or "").strip()
        excerpts[str(cid)] = text[:max_len] + ("…" if len(text) > max_len else "")
    return excerpts


def _merge_ordered_ragas_endpoints(
    planned: list[str], executed: list[str]
) -> list[str]:
    present = {ep for ep in (*planned, *executed) if ep}
    ordered = [ep for ep in RAGAS_ENDPOINTS if ep in present]
    for ep in (*planned, *executed):
        if ep and ep not in ordered:
            ordered.append(ep)
    return ordered


@router.get(
    "/eval/side-evidence",
    response_model=ApiResponse[dict],
    summary="最近若干次 RAGAS 语义评测跑批（含题库版本指纹与检索策略）",
)
async def list_side_evidence_runs(
    limit: int = Query(10, ge=1, le=100),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    rows = await list_ragas_runs_light(db, limit=limit)
    items: list[dict[str, Any]] = []
    for r in rows:
        endpoints = normalize_ragas_endpoints(
            endpoints=r.endpoints if isinstance(r.endpoints, list) else None,
            query_variant=r.query_variant,
        )
        raw_eps_sum = r.endpoints_summary if isinstance(r.endpoints_summary, list) else []
        endpoints_summary: list[dict[str, Any]] = []
        for entry in raw_eps_sum:
            if not isinstance(entry, dict):
                continue
            raw_ep_sum = entry.get("summary")
            ep_sum: dict[str, Any] = raw_ep_sum if isinstance(raw_ep_sum, dict) else entry
            endpoints_summary.append(
                {
                    "endpoint": entry.get("endpoint"),
                    "context_precision": ep_sum.get("context_precision"),
                    "context_recall": ep_sum.get("context_recall"),
                    "faithfulness": ep_sum.get("faithfulness"),
                    "answer_relevancy": ep_sum.get("answer_relevancy"),
                    "scored": ep_sum.get("scored"),
                    "count": ep_sum.get("count") or entry.get("case_count"),
                }
            )
        items.append(
            {
                "run_id": r.run_id,
                "status": r.status or "queued",
                "judge_model": r.judge_model,
                "error": r.error,
                "progress": r.progress,
                "summary": r.summary,
                "has_report": bool(r.has_report) or (r.summary is not None),
                "dataset_id": r.dataset_id,
                "dataset_version": r.dataset_version,
                "dataset_fingerprint": r.dataset_fingerprint,
                "query_variant": r.query_variant,
                "endpoints": endpoints,
                "endpoints_summary": endpoints_summary,
            }
        )
    return ok({"items": items, "limit": limit})


@router.get(
    "/eval/side-evidence/{run_id}/report",
    response_model=ApiResponse[dict],
    summary="读一次 RAGAS 语义评测跑批的报告原文（Markdown 文本，来自 PostgreSQL 或按需渲染）",
)
async def read_side_evidence_report(
    run_id: str = PathParam(..., description="触发时返回的 run_id"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        return ok({"run_id": run_id, "report": None})

    row = await get_ragas_run(db, run_id)
    if row is None:
        return ok({"run_id": run_id, "report": None})
    if row.report_markdown:
        return ok({"run_id": run_id, "report": row.report_markdown})
    if not row.summary:
        return ok({"run_id": run_id, "report": None})

    grouped = await list_all_ragas_cases_grouped(db, run_id)
    raw_eps_sum = row.endpoints_summary if isinstance(row.endpoints_summary, list) else []
    endpoints_detail = [
        {
            "endpoint": entry.get("endpoint"),
            "summary": entry.get("summary") or {},
            "cases": grouped.get(str(entry.get("endpoint") or ""), []),
        }
        for entry in raw_eps_sum
        if isinstance(entry, dict) and entry.get("endpoint")
    ]
    last_ep = (
        str(endpoints_detail[-1]["endpoint"])
        if endpoints_detail
        else (row.endpoints[-1] if row.endpoints else "rewrite")
    )
    last_case_objs = [
        CaseResult(
            id=str(c.get("id") or ""),
            type=str(c.get("type") or "unknown"),
            question=str(c.get("question") or ""),
            cp=c.get("cp"),
            cr=c.get("cr"),
            faithfulness=c.get("faithfulness"),
            answer_relevancy=c.get("answer_relevancy"),
            response=str(c.get("response") or ""),
            reference=str(c.get("reference") or ""),
            error=c.get("error"),
        )
        for c in grouped.get(last_ep, [])
    ]
    md = build_side_evidence_report(
        run_id=run_id,
        judge_model=row.judge_model or "unknown",
        summary=row.summary,
        results=last_case_objs,
        endpoints_detail=endpoints_detail or None,
    )
    return ok({"run_id": run_id, "report": md})


@router.get(
    "/eval/side-evidence/{run_id}/chunk-excerpts",
    response_model=ApiResponse[dict],
    summary="按需从评测知识库回表读取 RAGAS 检出 chunk 的正文预览（支持 ?chunk_ids= 精确回表）",
)
async def read_side_evidence_chunk_excerpts(
    run_id: str = PathParam(..., description="触发时返回的 run_id"),
    chunk_ids: str | None = Query(
        None, description="可选：逗号分隔的 chunk_id 列表（为空时回表该跑批全部已落库 chunk）"
    ),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        return ok({"run_id": run_id, "excerpts": {}})

    target_ids: list[str] = []
    if chunk_ids:
        seen: set[str] = set()
        for part in chunk_ids.split(","):
            cid = part.strip()
            if cid and cid not in seen:
                seen.add(cid)
                target_ids.append(cid)
    else:
        grouped = await list_all_ragas_cases_grouped(db, run_id)
        seen_all: set[str] = set()
        for ep_cases in grouped.values():
            for c in ep_cases:
                for cid in collect_ragas_chunk_ids(c):
                    if cid not in seen_all:
                        seen_all.add(cid)
                        target_ids.append(cid)

    excerpts = await _fetch_chunk_excerpts_by_ids(db, target_ids)
    return ok({"run_id": run_id, "excerpts": excerpts})


@router.get(
    "/eval/side-evidence/{run_id}/cases",
    response_model=ApiResponse[dict],
    summary="L1 分页查询 RAGAS 语义评测轻量逐题摘要（不读 detail_json）",
)
async def list_side_evidence_cases(
    run_id: str = PathParam(..., description="RAGAS 评测跑批 ID"),
    endpoint: str | None = Query(None, description="接口视角（默认取最后一个已执行接口）"),
    page: int = Query(1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(20, ge=1, le=100, description="每页条数（默认 20，最大 100）"),
    q: str = Query("", description="关键字（匹配题号、题型、问题）"),
    type: str = Query("all", description="按题型筛选（all 表示全部）"),
    score: str = Query(
        "all",
        pattern="^(all|low|high|error)$",
        description="按得分状态筛选：all / low(<60%) / high(>=80%) / error",
    ),
    sort: str = Query(
        "default",
        pattern="^(default|cp_asc|cr_asc|faith_asc|rel_asc)$",
        description="排序方式",
    ),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        raise AppError(ErrorCode.NOT_FOUND, f"RAGAS 评测记录不存在：{run_id}")
    row = await get_ragas_run(db, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"RAGAS 评测记录不存在：{run_id}")

    planned = normalize_ragas_endpoints(
        endpoints=row.endpoints if isinstance(row.endpoints, list) else None,
        query_variant=row.query_variant,
    )
    executed_raw = await list_ragas_case_endpoints(db, run_id)
    executed = _merge_ordered_ragas_endpoints([], executed_raw)
    endpoints = _merge_ordered_ragas_endpoints(planned, executed)

    if endpoint and endpoint.strip():
        active_endpoint: str | None = endpoint.strip().lower()
    elif executed:
        active_endpoint = executed[-1]
    elif endpoints:
        active_endpoint = endpoints[-1]
    else:
        active_endpoint = None

    if not active_endpoint:
        page_data: dict[str, Any] = {
            "items": [],
            "total": 0,
            "filtered_total": 0,
            "page": page,
            "page_size": page_size,
            "type_options": [],
        }
    else:
        page_data = await list_ragas_cases_page(
            db,
            run_id,
            active_endpoint,
            page=page,
            page_size=page_size,
            q=q,
            case_type=type,
            score=score,
            sort=sort,
        )

    return ok(
        {
            "run_id": run_id,
            "dataset_id": row.dataset_id,
            "endpoints": endpoints,
            "executed_endpoints": executed,
            "active_endpoint": active_endpoint,
            **page_data,
        }
    )


@router.get(
    "/eval/side-evidence/{run_id}/cases/{case_id}",
    response_model=ApiResponse[dict],
    summary="L2/L3 按需读取单道 RAGAS 题在指定接口下的完整详情、跨接口分数与内联正文预览",
)
async def get_side_evidence_case_detail_route(
    run_id: str = PathParam(..., description="RAGAS 评测跑批 ID"),
    case_id: str = PathParam(..., description="题目 ID"),
    endpoint: str = Query(..., min_length=1, description="目标接口（retrieve/rewrite/decompose/research）"),
    include_cross_scores: bool = Query(
        True, description="是否附带该题跨接口轻量分数行（题内切换时传 false）"
    ),
    include_excerpts: bool = Query(
        True, description="是否内联回表该题涉及 chunk 的正文预览（默认 true）"
    ),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        raise AppError(ErrorCode.NOT_FOUND, f"RAGAS 评测记录不存在：{run_id}")
    row = await get_ragas_run(db, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"RAGAS 评测记录不存在：{run_id}")

    norm_ep = endpoint.strip().lower()
    case_row = await get_ragas_case_detail(db, run_id, norm_ep, case_id)
    if case_row is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"该题在接口 {norm_ep} 下暂无落库明细：{case_id}",
        )

    case_dict = serialize_ragas_case_full(case_row)
    planned = normalize_ragas_endpoints(
        endpoints=row.endpoints if isinstance(row.endpoints, list) else None,
        query_variant=row.query_variant,
    )
    cross_scores = (
        await list_cross_endpoint_scores(db, run_id, case_id, planned_endpoints=planned)
        if include_cross_scores
        else None
    )
    excerpts = (
        await _fetch_chunk_excerpts_by_ids(db, collect_ragas_chunk_ids(case_dict))
        if include_excerpts
        else {}
    )
    return ok(
        {
            "run_id": run_id,
            "case_id": case_id,
            "endpoint": norm_ep,
            "case": case_dict,
            "cross_endpoint_scores": cross_scores,
            "excerpts": excerpts,
        }
    )


@router.delete(
    "/eval/side-evidence/{run_id}",
    response_model=ApiResponse[dict],
    summary="删除一条已完成/失败的 RAGAS 语义评测记录及其逐题明细（运行中或排队中不可删）",
)
async def delete_side_evidence_run(
    run_id: str = PathParam(..., description="RAGAS 评测跑批 ID"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        raise AppError(ErrorCode.PARAM_ERROR, f"无效的 RAGAS 跑批 ID：{run_id}")
    row = await get_ragas_run(db, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"RAGAS 评测记录不存在：{run_id}")

    cur_status = str(row.status or "queued").lower()
    if cur_status in ("queued", "running"):
        raise AppError(
            ErrorCode.PARAM_ERROR,
            "运行中或排队中的 RAGAS 评测任务不可删除，请等待执行完成",
        )

    await delete_ragas_run_and_cases(db, run_id)
    return ok({"run_id": run_id, "deleted": True})


@router.get(
    "/eval/side-evidence/{run_id}",
    response_model=ApiResponse[dict],
    summary="L0 读一次 RAGAS 语义评测跑批的状态、进度与四维汇总（默认不含逐题明细）",
)
async def side_evidence_status(
    run_id: str = PathParam(..., description="触发时返回的 run_id"),
    include_cases: bool = Query(
        False,
        description="兼容开关：为 true 时附带全量逐题明细（默认 false，请改用 /cases 分页接口）",
    ),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        return _queued(run_id)

    row = await get_ragas_run(db, run_id)
    if row is None:
        return _queued(run_id)

    endpoints = normalize_ragas_endpoints(
        endpoints=row.endpoints if isinstance(row.endpoints, list) else None,
        query_variant=row.query_variant,
    )
    raw_eps_sum = row.endpoints_summary if isinstance(row.endpoints_summary, list) else []
    grouped_cases = await list_all_ragas_cases_grouped(db, run_id) if include_cases else {}

    endpoints_detail: list[dict[str, Any]] = []
    for entry in raw_eps_sum:
        if not isinstance(entry, dict) or not entry.get("endpoint"):
            continue
        ep_name = str(entry["endpoint"])
        raw_ep_sum2 = entry.get("summary")
        ep_sum2: dict[str, Any] = raw_ep_sum2 if isinstance(raw_ep_sum2, dict) else {}
        item: dict[str, Any] = {
            "endpoint": ep_name,
            "summary": ep_sum2,
            "case_count": int(entry.get("case_count") or ep_sum2.get("count") or 0),
        }
        if include_cases:
            item["cases"] = grouped_cases.get(ep_name, [])
        endpoints_detail.append(item)

    if not endpoints_detail and row.summary is not None:
        fallback_ep = endpoints[0]
        item_fb: dict[str, Any] = {
            "endpoint": fallback_ep,
            "summary": row.summary,
            "case_count": int(row.summary.get("count") or 0),
        }
        if include_cases:
            item_fb["cases"] = grouped_cases.get(fallback_ep, [])
        endpoints_detail.append(item_fb)

    top_cases: list[dict[str, Any]] = []
    if include_cases and endpoints_detail:
        top_cases = list(endpoints_detail[-1].get("cases") or [])

    has_report = bool(row.report_markdown) or (row.summary is not None)
    return ok(
        {
            "run_id": run_id,
            "status": row.status or "queued",
            "judge_model": row.judge_model,
            "error": row.error,
            "summary": row.summary,
            "has_report": has_report,
            "report_path": f"db://{run_id}/report.md" if has_report else None,
            "progress": row.progress,
            "dataset_id": row.dataset_id,
            "dataset_version": row.dataset_version,
            "dataset_fingerprint": row.dataset_fingerprint,
            "query_variant": row.query_variant,
            "endpoints": endpoints,
            "endpoints_detail": endpoints_detail,
            "cases": top_cases,
        }
    )


# ──────────────────────────────────────────────── 评测子系统：数据集与阶梯跑批（#231 / #255）

DEFAULT_CORPUS_DIR = REPO_ROOT / "eval" / "corpus"
DEFAULT_QUESTIONS_PATH = REPO_ROOT / "eval" / "questions.json"
EVAL_SUBSYSTEM_RUNS_ROOT = REPO_ROOT / "eval" / "runs" / "subsystem"
BUILTIN_DATASET_ID = DEFAULT_BUILTIN_DATASET_ID

_LoadedBuiltinSpec = tuple[
    BuiltinDatasetSpec,
    dict[str, Any],
    str,
    int,
    int,
    str,
    dict[str, Any],
]


def _load_eval_corpus() -> dict[str, str]:
    """读取默认评测语料库（独立无参函数便于既有单测注入）。"""

    return load_corpus(DEFAULT_CORPUS_DIR)


def _load_corpus_for_spec(spec: BuiltinDatasetSpec) -> dict[str, str]:
    if spec.dataset_id == BUILTIN_DATASET_ID and spec.corpus_dir == DEFAULT_CORPUS_DIR:
        return _load_eval_corpus()
    return load_corpus(spec.corpus_dir)


def _load_builtin_dataset_spec(spec: BuiltinDatasetSpec) -> _LoadedBuiltinSpec | None:
    """同步读取单个内置评测集题库与语料摘要（供 ``asyncio.to_thread`` 调用）。"""

    if not spec.is_available():
        return None
    try:
        payload = json.loads(spec.questions_path.read_text(encoding="utf-8"))
        corpus = _load_corpus_for_spec(spec)
    except (OSError, ValueError, AppError) as exc:
        logger.warning(
            "failed to load builtin eval dataset",
            dataset_id=spec.dataset_id,
            error=str(exc),
        )
        return None

    c_hash = compute_corpus_hash(corpus)
    questions = payload.get("questions") or []
    q_count = len(questions)
    k_val = int(payload.get("k") or 5)
    description = spec.format_description(q_count)
    validation_stats = {
        "ok": True,
        "source": "builtin",
        "questions": q_count,
        "corpus_hash": c_hash,
    }
    return spec, payload, c_hash, q_count, k_val, description, validation_stats


def _load_missing_builtin_rows(specs: list[BuiltinDatasetSpec]) -> list[EvalDataset]:
    """在后台线程中构造尚未落库的就绪内置评测集只读视图（不写库，严格遵守 ADR-0024）。"""

    rows: list[EvalDataset] = []
    for spec in specs:
        loaded = _load_builtin_dataset_spec(spec)
        if loaded is not None:
            rows.append(_new_builtin_dataset_row(loaded))
    return rows


def _new_builtin_dataset_row(loaded: _LoadedBuiltinSpec) -> EvalDataset:
    spec, payload, c_hash, q_count, k_val, description, validation_stats = loaded
    timestamp = now()
    return EvalDataset(
        id=spec.dataset_id,
        name=spec.name,
        version=spec.version,
        track=spec.track,
        description=description,
        k=k_val,
        question_count=q_count,
        corpus_hash=c_hash,
        dataset_fingerprint=compute_dataset_fingerprint(payload),
        payload_json=payload,
        validation_stats=validation_stats,
        source="builtin",
        created_by="system",
        created_at=timestamp,
        updated_at=timestamp,
    )


async def _insert_builtin_dataset_row(
    db: AsyncSession,
    row: EvalDataset,
    *,
    dataset_id: str,
) -> EvalDataset | None:
    """并发安全地写入内置评测集行；遇主键冲突时回滚子事务并重读已有记录。"""

    try:
        if callable(getattr(db, "begin_nested", None)):
            async with db.begin_nested():
                db.add(row)
                await db.flush()
        else:
            db.add(row)
            await db.flush()
    except IntegrityError:
        return await db.get(EvalDataset, dataset_id)
    return row


async def _ensure_builtin_dataset(
    db: AsyncSession,
    dataset_id: str,
    *,
    commit: bool = True,
) -> EvalDataset | None:
    """确保指定内置评测集在写路径触发时已落库；已有记录直接返回，不读盘也不改写。"""

    existing = await db.get(EvalDataset, dataset_id)
    if existing is not None:
        return existing

    spec = get_builtin_dataset(dataset_id)
    if spec is None:
        return None

    loaded = await asyncio.to_thread(_load_builtin_dataset_spec, spec)
    if loaded is None:
        return None

    row = _new_builtin_dataset_row(loaded)
    persisted = await _insert_builtin_dataset_row(db, row, dataset_id=dataset_id)
    if persisted is not None and commit:
        await async_commit_now(db)
    return persisted


async def sync_builtin_dataset(
    db: AsyncSession,
    dataset_id: str,
    *,
    commit: bool = True,
) -> EvalDataset | None:
    """显式将指定仓库内置评测集同步进数据库（供显式同步接口或运维脚本调用，不在 GET 读路径触发）。"""

    spec = get_builtin_dataset(dataset_id)
    existing = await db.get(EvalDataset, dataset_id)
    if spec is None:
        return existing

    loaded = await asyncio.to_thread(_load_builtin_dataset_spec, spec)
    if loaded is None:
        return existing

    _spec, payload, c_hash, q_count, k_val, expected_desc, expected_stats = loaded
    if existing is None:
        row = _new_builtin_dataset_row(loaded)
        persisted = await _insert_builtin_dataset_row(db, row, dataset_id=dataset_id)
        if persisted is not None and commit:
            await async_commit_now(db)
        return persisted

    fp = compute_dataset_fingerprint(payload)
    if existing.source == "builtin" and (
        existing.name != spec.name
        or existing.version != spec.version
        or getattr(existing, "track", "standard") != spec.track
        or existing.question_count != q_count
        or existing.corpus_hash != c_hash
        or getattr(existing, "dataset_fingerprint", "") != fp
        or existing.k != k_val
        or existing.description != expected_desc
        or existing.payload_json != payload
        or existing.validation_stats != expected_stats
    ):
        existing.name = spec.name
        existing.version = spec.version
        existing.track = spec.track
        existing.description = expected_desc
        existing.k = k_val
        existing.question_count = q_count
        existing.corpus_hash = c_hash
        existing.dataset_fingerprint = fp
        existing.payload_json = payload
        existing.validation_stats = expected_stats
        existing.updated_at = now()
        await db.flush()
        if commit:
            await async_commit_now(db)
    return existing


async def sync_builtin_datasets(
    db: AsyncSession,
    *,
    commit: bool = True,
) -> list[EvalDataset]:
    """显式同步注册表中全部磁盘已就绪的内置评测集。"""

    specs = await asyncio.to_thread(lambda: list(list_builtin_datasets(only_available=True)))
    synced: list[EvalDataset] = []
    for spec in specs:
        row = await sync_builtin_dataset(db, spec.dataset_id, commit=False)
        if row is not None:
            synced.append(row)
    if commit:
        await async_commit_now(db)
    return synced


async def sync_builtin_golden_dataset(
    db: AsyncSession,
    *,
    commit: bool = True,
) -> EvalDataset | None:
    """向后兼容别名：显式同步内置 ``golden-v1`` 题库。"""

    return await sync_builtin_dataset(db, BUILTIN_DATASET_ID, commit=commit)


async def _resolve_dataset(
    db: AsyncSession,
    dataset_id: str,
    *,
    persist: bool = True,
    commit: bool = False,
) -> EvalDataset:
    spec = get_builtin_dataset(dataset_id)
    if spec is not None:
        if persist:
            row = await _ensure_builtin_dataset(db, dataset_id, commit=commit)
        else:
            row = await db.get(EvalDataset, dataset_id)
            if row is None:
                loaded = await asyncio.to_thread(_load_builtin_dataset_spec, spec)
                row = _new_builtin_dataset_row(loaded) if loaded is not None else None
    else:
        row = await db.get(EvalDataset, dataset_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测集不存在：{dataset_id}")
    return row


def _effective_dataset_fingerprint(row: EvalDataset) -> str:
    fp = getattr(row, "dataset_fingerprint", "") or ""
    if fp:
        return fp
    return compute_dataset_fingerprint(row.payload_json or {})


def _effective_dataset_track(row: EvalDataset) -> str:
    track = getattr(row, "track", "") or ""
    if track:
        return track
    spec = get_builtin_dataset(row.id)
    if spec is not None:
        return spec.track
    payload = row.payload_json if isinstance(row.payload_json, dict) else {}
    return str(payload.get("track") or "standard")


def _serialize_dataset(row: EvalDataset, *, include_payload: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": row.id,
        "name": row.name,
        "version": row.version,
        "track": _effective_dataset_track(row),
        "description": row.description,
        "k": row.k,
        "question_count": row.question_count,
        "corpus_hash": row.corpus_hash,
        "dataset_fingerprint": _effective_dataset_fingerprint(row),
        "validation_stats": row.validation_stats,
        "source": row.source,
        "editable": True,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
    if include_payload:
        data["payload"] = row.payload_json
        questions = (
            (row.payload_json or {}).get("questions") if isinstance(row.payload_json, dict) else []
        )
        data["questions"] = list(questions) if isinstance(questions, list) else []
    return data


async def _latest_dataset_meta_map(
    db: AsyncSession, dataset_ids: set[str]
) -> dict[str, tuple[str, str]]:
    """批量查询每个 dataset_id 当前最新的 ``(version, dataset_fingerprint)``。"""

    meta: dict[str, tuple[str, str]] = {}
    if not dataset_ids:
        return meta
    db_rows = (
        (await db.execute(select(EvalDataset).where(EvalDataset.id.in_(dataset_ids))))
        .scalars()
        .all()
    )
    for ds in db_rows:
        meta[ds.id] = (ds.version, _effective_dataset_fingerprint(ds))
    missing = [ds_id for ds_id in dataset_ids if ds_id not in meta]
    for ds_id in missing:
        spec = get_builtin_dataset(ds_id)
        if spec is None:
            continue
        loaded = await asyncio.to_thread(_load_builtin_dataset_spec, spec)
        if loaded is not None:
            ds_row = _new_builtin_dataset_row(loaded)
            meta[ds_id] = (ds_row.version, _effective_dataset_fingerprint(ds_row))
    return meta


def _serialize_run(
    row: EvalRun,
    *,
    latest_dataset_meta: tuple[str, str] | None = None,
) -> dict[str, Any]:
    summary_metrics = row.summary_metrics
    comp = row.comparability_key if isinstance(row.comparability_key, dict) else {}
    run_ds_ver = str(comp.get("dataset_version") or "")
    run_ds_fp = str(comp.get("dataset_fingerprint") or "")
    latest_ver = latest_dataset_meta[0] if latest_dataset_meta else ""
    latest_fp = latest_dataset_meta[1] if latest_dataset_meta else ""
    if latest_fp and run_ds_fp:
        dataset_outdated = run_ds_fp != latest_fp
    elif latest_ver and run_ds_ver:
        dataset_outdated = run_ds_ver != latest_ver
    else:
        dataset_outdated = False
    return {
        "id": row.id,
        "dataset_id": row.dataset_id,
        "dataset_version": run_ds_ver,
        "dataset_fingerprint": run_ds_fp,
        "latest_dataset_version": latest_ver,
        "latest_dataset_fingerprint": latest_fp,
        "dataset_outdated": dataset_outdated,
        "run_type": row.run_type,
        "stages": list(row.stages or ()),
        "status": row.status,
        "config_snapshot": row.config_snapshot,
        "comparability_key": row.comparability_key,
        "budget_estimate": row.budget_estimate,
        "progress": row.progress,
        "summary_metrics": summary_metrics,
        "artifact_path": row.artifact_path,
        "hatchet_run_id": row.hatchet_run_id,
        "is_baseline": row.is_baseline,
        "error": row.error,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


class DatasetImportRequest(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=128)
    version: str = Field("v1", min_length=1, max_length=32)
    description: str | None = Field(None, max_length=512)
    source: str = Field("custom", max_length=32)
    corpus_ref: str | None = Field(None, max_length=64)
    payload: dict[str, Any]


class FeedbackExportRequest(BaseModel):
    max_score: int = Field(2, ge=1, le=5)
    days: int = Field(30, ge=1, le=365)
    limit: int = Field(50, ge=1, le=500)
    k: int = Field(5, ge=1, le=50)
    kb_ids: list[str] | None = None
    tenant_id: str | None = None


class RunEstimateRequest(BaseModel):
    dataset_id: str = Field(BUILTIN_DATASET_ID, min_length=1, max_length=64)
    run_type: EvalRunType | None = None
    select: str | list[str] | None = None
    conditions: list[str] | None = None
    dry_run: bool = False
    avg_sub_queries: int = Field(3, ge=1, le=10)


class RunTriggerRequest(BaseModel):
    dataset_id: str = Field(BUILTIN_DATASET_ID, min_length=1, max_length=64)
    run_type: EvalRunType | None = None
    select: str | list[str] | None = None
    conditions: list[str] | None = None
    dry_run: bool = False
    top_k: int | None = Field(None, ge=1, le=50)
    min_overlap: float = Field(0.3, ge=0.0, le=1.0)
    rebuild: bool = False
    avg_sub_queries: int = Field(3, ge=1, le=10)
    confirm_budget: bool = False


@router.get(
    "/eval/datasets",
    response_model=ApiResponse[dict],
    summary="列出已导入与仓库内置的评测数据集（严格只读，ADR-0024）",
)
async def list_eval_datasets(
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    rows = list(
        (await db.execute(select(EvalDataset).order_by(EvalDataset.created_at.desc())))
        .scalars()
        .all()
    )
    existing_ids = {r.id for r in rows}
    missing_specs = [
        spec
        for spec in list_builtin_datasets(only_available=False)
        if spec.dataset_id not in existing_ids
    ]
    synthesized: list[EvalDataset] = []
    if missing_specs:
        synthesized = await asyncio.to_thread(_load_missing_builtin_rows, missing_specs)
    return ok({"items": [_serialize_dataset(r) for r in [*rows, *synthesized]]})


class DatasetQuestionCreateRequest(BaseModel):
    id: str | None = Field(None, max_length=64)
    query: str = Field(..., min_length=1, max_length=2000)
    type: str = Field("factual", min_length=1, max_length=64)
    slice: str = Field("", max_length=64)
    note: str = Field("", max_length=500)
    reference: str = Field("", max_length=4000)
    relevant: list[dict[str, Any]] = Field(default_factory=list)
    trap: list[dict[str, Any]] = Field(default_factory=list)


class DatasetQuestionPatchRequest(BaseModel):
    query: str | None = Field(None, min_length=1, max_length=2000)
    type: str | None = Field(None, min_length=1, max_length=64)
    slice: str | None = Field(None, max_length=64)
    note: str | None = Field(None, max_length=500)
    reference: str | None = Field(None, max_length=4000)
    relevant: list[dict[str, Any]] | None = None
    trap: list[dict[str, Any]] | None = None


async def _count_runs_for_dataset(db: AsyncSession, dataset_id: str) -> int:
    rows = (
        (await db.execute(select(EvalRun).where(EvalRun.dataset_id == dataset_id))).scalars().all()
    )
    return len(rows)


def _apply_dataset_mutation(row: EvalDataset, questions: list[dict[str, Any]]) -> None:
    payload = dict(row.payload_json or {})
    payload["questions"] = questions
    payload.setdefault("k", row.k)
    payload.setdefault("track", _effective_dataset_track(row))
    row.payload_json = payload
    row.question_count = len(questions)
    row.version = bump_dataset_version(row.version)
    row.dataset_fingerprint = compute_dataset_fingerprint(payload)
    row.source = "custom"
    row.updated_at = now()


@router.get(
    "/eval/datasets/{dataset_id}",
    response_model=ApiResponse[dict],
    summary="查看评测集详情与全部题目明细（含版本指纹与历史跑批兼容性统计）",
)
async def get_eval_dataset_detail(
    dataset_id: str = PathParam(..., description="评测集 ID"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    row = await _resolve_dataset(db, dataset_id, persist=False)
    runs = (
        (await db.execute(select(EvalRun).where(EvalRun.dataset_id == dataset_id))).scalars().all()
    )
    latest_fp = _effective_dataset_fingerprint(row)
    outdated_count = 0
    for r in runs:
        comp = r.comparability_key if isinstance(r.comparability_key, dict) else {}
        r_fp = str(comp.get("dataset_fingerprint") or "")
        r_ver = str(comp.get("dataset_version") or "")
        if (r_fp and r_fp != latest_fp) or (not r_fp and r_ver and r_ver != row.version):
            outdated_count += 1
    data = _serialize_dataset(row, include_payload=True)
    data["run_count"] = len(runs)
    data["outdated_run_count"] = outdated_count
    return ok(data)


@router.post(
    "/eval/datasets/{dataset_id}/questions",
    response_model=ApiResponse[dict],
    summary="向评测集新增一道题目（自动递增版本号并重算版本指纹）",
)
async def add_eval_dataset_question(
    body: DatasetQuestionCreateRequest,
    dataset_id: str = PathParam(..., description="评测集 ID"),
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    row = await _resolve_dataset(db, dataset_id, persist=True, commit=False)
    questions = [
        dict(q) for q in ((row.payload_json or {}).get("questions") or []) if isinstance(q, dict)
    ]
    existing_ids = {str(q.get("id") or "") for q in questions}
    qid = (body.id or "").strip() or f"q-{uuid4().hex[:8]}"
    if qid in existing_ids:
        raise AppError(ErrorCode.PARAM_ERROR, f"题目 ID 已存在：{qid}")

    new_question: dict[str, Any] = {
        "id": qid,
        "query": body.query.strip(),
        "type": body.type.strip(),
        "slice": body.slice.strip(),
        "note": body.note.strip(),
        "relevant": list(body.relevant),
        "trap": list(body.trap),
    }
    if body.reference.strip():
        new_question["reference"] = body.reference.strip()
    questions.append(new_question)
    _apply_dataset_mutation(row, questions)
    await db.flush()
    affected_runs = await _count_runs_for_dataset(db, dataset_id)
    return ok(
        {
            "dataset": _serialize_dataset(row, include_payload=True),
            "question": new_question,
            "affected_runs": affected_runs,
        }
    )


@router.patch(
    "/eval/datasets/{dataset_id}/questions/{question_id}",
    response_model=ApiResponse[dict],
    summary="编辑评测集中的单道题目（自动递增版本号并重算版本指纹）",
)
async def patch_eval_dataset_question(
    body: DatasetQuestionPatchRequest,
    dataset_id: str = PathParam(..., description="评测集 ID"),
    question_id: str = PathParam(..., description="题目 ID"),
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    row = await _resolve_dataset(db, dataset_id, persist=True, commit=False)
    questions = [
        dict(q) for q in ((row.payload_json or {}).get("questions") or []) if isinstance(q, dict)
    ]
    target = next((q for q in questions if str(q.get("id") or "") == question_id), None)
    if target is None:
        raise AppError(ErrorCode.NOT_FOUND, f"题目不存在：{question_id}")

    if body.query is not None:
        target["query"] = body.query.strip()
    if body.type is not None:
        target["type"] = body.type.strip()
    if body.slice is not None:
        target["slice"] = body.slice.strip()
    if body.note is not None:
        target["note"] = body.note.strip()
    if body.reference is not None:
        target["reference"] = body.reference.strip()
    if body.relevant is not None:
        target["relevant"] = list(body.relevant)
    if body.trap is not None:
        target["trap"] = list(body.trap)

    _apply_dataset_mutation(row, questions)
    await db.flush()
    affected_runs = await _count_runs_for_dataset(db, dataset_id)
    return ok(
        {
            "dataset": _serialize_dataset(row, include_payload=True),
            "question": target,
            "affected_runs": affected_runs,
        }
    )


@router.delete(
    "/eval/datasets/{dataset_id}/questions/{question_id}",
    response_model=ApiResponse[dict],
    summary="删除评测集中的单道题目（自动递增版本号并重算版本指纹）",
)
async def delete_eval_dataset_question(
    dataset_id: str = PathParam(..., description="评测集 ID"),
    question_id: str = PathParam(..., description="题目 ID"),
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    row = await _resolve_dataset(db, dataset_id, persist=True, commit=False)
    questions = [
        dict(q) for q in ((row.payload_json or {}).get("questions") or []) if isinstance(q, dict)
    ]
    remaining = [q for q in questions if str(q.get("id") or "") != question_id]
    if len(remaining) == len(questions):
        raise AppError(ErrorCode.NOT_FOUND, f"题目不存在：{question_id}")
    if not remaining:
        raise AppError(ErrorCode.PARAM_ERROR, "评测集至少需保留 1 道题目，不能删空")

    _apply_dataset_mutation(row, remaining)
    await db.flush()
    affected_runs = await _count_runs_for_dataset(db, dataset_id)
    return ok(
        {
            "dataset": _serialize_dataset(row, include_payload=True),
            "deleted_question_id": question_id,
            "affected_runs": affected_runs,
        }
    )


@router.post(
    "/eval/datasets/sync",
    response_model=ApiResponse[dict],
    summary="显式同步仓库内置评测集至数据库",
)
async def sync_builtin_eval_datasets(
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    synced = await sync_builtin_datasets(db, commit=False)
    return ok(
        {
            "items": [_serialize_dataset(r) for r in synced],
            "synced_count": len(synced),
        }
    )


def _read_suite_r_question_count(path: Path) -> int | None:
    """同步读取内置 Suite R 题库文件的题目数（供 ``asyncio.to_thread`` 调用）。"""

    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    questions = payload.get("questions") if isinstance(payload, dict) else None
    return len(questions) if isinstance(questions, list) else None


async def _resolve_suite_r_question_count(dataset_row: EvalDataset) -> int:
    """解析 Suite R 评测题数：内置集若配置独立 ``suite_r_cases_path`` 则按其题数计数。"""

    spec = get_builtin_dataset(dataset_row.id)
    if spec is not None and spec.suite_r_cases_path is not None:
        sr_count = await asyncio.to_thread(_read_suite_r_question_count, spec.suite_r_cases_path)
        if sr_count is not None:
            return max(0, sr_count)
    return max(0, int(dataset_row.question_count))


@router.post(
    "/eval/datasets",
    response_model=ApiResponse[dict],
    summary="校验并导入自定义评测集 JSON",
)
async def import_eval_dataset(
    body: DatasetImportRequest,
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    canonical_corpus_ref: str | None = None
    if body.corpus_ref:
        ref = body.corpus_ref.strip()
        spec = get_builtin_dataset(ref)
        is_avail = await asyncio.to_thread(spec.is_available) if spec is not None else False
        if spec is None or not is_avail:
            raise AppError(
                ErrorCode.PARAM_ERROR,
                f"不支持或未就绪的语料引用 corpus_ref：{body.corpus_ref}",
            )
        corpus = await asyncio.to_thread(_load_corpus_for_spec, spec)
        canonical_corpus_ref = spec.dataset_id
    else:
        corpus = await asyncio.to_thread(_load_eval_corpus)
    report = validate_dataset(body.payload, corpus)
    if not report.ok:
        raise AppError(
            ErrorCode.REQUEST_VALIDATION_ERROR,
            "评测集校验失败：" + "；".join(report.problems[:5]),
            data=report.to_dict(),
        )

    c_hash = str(report.stats.get("corpus_hash") or compute_corpus_hash(corpus))
    q_count = int(report.stats.get("questions") or len(body.payload.get("questions", [])))
    k_val = int(body.payload.get("k") or 5)
    validation_payload = report.to_dict()
    if canonical_corpus_ref is not None:
        validation_payload["corpus_ref"] = canonical_corpus_ref

    ds_fp = compute_dataset_fingerprint(body.payload)
    ds_track = str(body.payload.get("track") or "standard")
    existing = await db.get(EvalDataset, body.id)
    if existing is None:
        row = EvalDataset(
            id=body.id,
            name=body.name,
            version=body.version,
            track=ds_track,
            description=body.description,
            k=k_val,
            question_count=q_count,
            corpus_hash=c_hash,
            dataset_fingerprint=ds_fp,
            payload_json=body.payload,
            validation_stats=validation_payload,
            source=body.source,
            created_by=identity.username,
            created_at=now(),
            updated_at=now(),
        )
        db.add(row)
    else:
        existing.name = body.name
        existing.version = body.version
        existing.track = ds_track
        existing.description = body.description
        existing.k = k_val
        existing.question_count = q_count
        existing.corpus_hash = c_hash
        existing.dataset_fingerprint = ds_fp
        existing.payload_json = body.payload
        existing.validation_stats = validation_payload
        existing.source = body.source
        existing.updated_at = now()
        row = existing

    return ok({"dataset": _serialize_dataset(row), "validation": report.to_dict()})


@router.post(
    "/eval/datasets/export-feedback",
    response_model=ApiResponse[dict],
    summary="从线上低分检索反馈导出待标注草稿集",
)
async def export_feedback_dataset_draft(
    body: FeedbackExportRequest,
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    try:
        draft = await export_low_score_feedback_draft(
            db,
            max_score=body.max_score,
            days=body.days,
            limit=body.limit,
            k=body.k,
            kb_ids=body.kb_ids,
            tenant_id=body.tenant_id,
        )
    except RuntimeError as exc:
        raise AppError(ErrorCode.PARAM_ERROR, str(exc)) from exc
    return ok({"draft": draft})


@router.post(
    "/eval/runs/estimate",
    response_model=ApiResponse[dict],
    summary="跑前预算预估（计算预估调用次数与费用）",
)
async def estimate_eval_run_budget(
    body: RunEstimateRequest,
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    dataset_row = await _resolve_dataset(db, body.dataset_id, persist=False)
    if _effective_dataset_track(dataset_row) == "ragas":
        raise AppError(
            ErrorCode.PARAM_ERROR,
            "该评测集为 RAGAS 语义评测专用题库，请在「RAGAS 语义评测」页运行",
        )
    q_count = max(0, int(dataset_row.question_count))
    try:
        if body.run_type == EvalRunType.SUITE_R:
            sr_q_count = await _resolve_suite_r_question_count(dataset_row)
            conditions = tuple(
                c.strip().upper() for c in (body.conditions or ["A", "B", "C"]) if c.strip()
            )
            estimate = estimate_suite_r_budget(
                question_count=sr_q_count,
                conditions=conditions,
                dry_run=body.dry_run,
            )
        else:
            stages = parse_stage_selection(body.select)
            estimate = estimate_ladder_budget(
                stages,
                question_count=q_count,
                avg_sub_queries=body.avg_sub_queries,
            )
    except ValueError as exc:
        raise AppError(ErrorCode.PARAM_ERROR, str(exc)) from exc
    return ok(estimate.to_dict())


async def _dispatch_eval_run_and_persist_id(
    run_row: EvalRun,
    *,
    run_id: str,
    resume: bool = False,
) -> None:
    """在评测记录提交后原生异步触发 Hatchet 任务，并经独立短事务回写 ``hatchet_run_id``。"""

    hatchet_run_id = await enqueue_eval_run(run_id=run_id, resume=resume)
    if not hatchet_run_id:
        return
    run_row.hatchet_run_id = hatchet_run_id
    persist_db: AsyncSession | None = None
    try:
        persist_db = async_session_factory()()
        async with async_transaction(persist_db):
            persisted = await persist_db.get(EvalRun, run_id)
            if persisted is not None:
                persisted.hatchet_run_id = hatchet_run_id
    except Exception:  # noqa: BLE001 - 任务已派发，回写 run_id 失败仅告警而不破坏主响应
        logger.warning(
            "failed to persist hatchet_run_id for eval run",
            run_id=run_id,
            hatchet_run_id=hatchet_run_id,
            exc_info=True,
        )
    finally:
        if persist_db is not None:
            await persist_db.close()


async def _cancel_eval_run_safely(run_id: str, hatchet_run_id: str) -> None:
    """在 DB 终态提交后尽力取消远端 Hatchet 运行；远端异常只记告警而不返回 HTTP 500。"""

    try:
        await cancel_dispatched_eval_run(hatchet_run_id=hatchet_run_id)
    except Exception:  # noqa: BLE001 - DB 取消态已落库，远端取消失败不应覆写为 500
        logger.warning(
            "failed to cancel dispatched Hatchet eval run",
            run_id=run_id,
            hatchet_run_id=hatchet_run_id,
            exc_info=True,
        )


@router.post(
    "/eval/runs",
    response_model=ApiResponse[dict],
    summary="触发单阶段、渐进式阶梯或 Suite R 评测（超限需预算确认）",
)
async def trigger_eval_run(
    body: RunTriggerRequest,
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    dataset_row = await _resolve_dataset(db, body.dataset_id, persist=True, commit=False)
    if _effective_dataset_track(dataset_row) == "ragas":
        raise AppError(
            ErrorCode.PARAM_ERROR,
            "该评测集为 RAGAS 语义评测专用题库，请在「RAGAS 语义评测」页运行",
        )
    q_count = max(0, int(dataset_row.question_count))
    is_suite_r = body.run_type == EvalRunType.SUITE_R
    sr_q_count = q_count
    try:
        if is_suite_r:
            sr_q_count = await _resolve_suite_r_question_count(dataset_row)
            conditions = tuple(
                c.strip().upper() for c in (body.conditions or ["A", "B", "C"]) if c.strip()
            )
            estimate = estimate_suite_r_budget(
                question_count=sr_q_count,
                conditions=conditions,
                dry_run=body.dry_run,
            )
            stages_list = list(conditions)
        else:
            stages = parse_stage_selection(body.select)
            estimate = estimate_ladder_budget(
                stages,
                question_count=q_count,
                avg_sub_queries=body.avg_sub_queries,
            )
            stages_list = list(stages)
    except ValueError as exc:
        raise AppError(ErrorCode.PARAM_ERROR, str(exc)) from exc

    if estimate.requires_confirmation and not body.confirm_budget:
        raise AppError(
            ErrorCode.PARAM_ERROR,
            "评测预算超出阈值，请先查看预算预估并显式确认后执行",
            data=estimate.to_dict(),
        )

    run_id = f"{new_run_id()}-{uuid4().hex[:6]}"
    resolved_top_k = body.top_k if body.top_k is not None else int(dataset_row.k)
    total_steps = (
        max(1, sr_q_count * len(stages_list)) if is_suite_r else len(stages_list) * max(1, q_count)
    )

    corpus_ref = (dataset_row.validation_stats or {}).get("corpus_ref")
    if is_suite_r:
        run_type_val: str = EvalRunType.SUITE_R
        config_snapshot: dict[str, Any] = {
            "conditions": stages_list,
            "dry_run": body.dry_run,
            "confirm_budget": body.confirm_budget,
        }
        if corpus_ref:
            config_snapshot["corpus_ref"] = corpus_ref
        comparability_key: dict[str, Any] = {
            "dataset_id": dataset_row.id,
            "dataset_version": dataset_row.version,
            "corpus_hash": dataset_row.corpus_hash,
            "scoring_criterion": "suite_r",
            "conditions": stages_list,
        }
    else:
        run_type_val = EvalRunType.LADDER if len(stages_list) > 1 else EvalRunType.STAGE
        split_strategies = sorted({get_stage_spec(s).split_strategy for s in stages_list})
        split_strategy = split_strategies[0] if len(split_strategies) == 1 else "mixed"
        config_snapshot = {
            "top_k": resolved_top_k,
            "min_overlap": body.min_overlap,
            "rebuild": body.rebuild,
            "avg_sub_queries": body.avg_sub_queries,
            "confirm_budget": body.confirm_budget,
        }
        if corpus_ref:
            config_snapshot["corpus_ref"] = corpus_ref
        comparability_key = {
            "dataset_id": dataset_row.id,
            "dataset_version": dataset_row.version,
            "dataset_fingerprint": _effective_dataset_fingerprint(dataset_row),
            "corpus_hash": dataset_row.corpus_hash,
            "split_strategy": split_strategy,
            "k": resolved_top_k,
            "min_overlap": body.min_overlap,
            "scoring_criterion": "span_overlap",
        }

    run_row = EvalRun(
        id=run_id,
        dataset_id=dataset_row.id,
        run_type=run_type_val,
        stages=stages_list,
        status=EvalRunStatus.QUEUED,
        config_snapshot=config_snapshot,
        comparability_key=comparability_key,
        budget_estimate=estimate.to_dict(),
        progress={"done": 0, "total": total_steps, "current_stage": None},
        created_by=identity.username,
        created_at=now(),
    )
    db.add(run_row)
    await async_commit_now(db)
    await _dispatch_eval_run_and_persist_id(run_row, run_id=run_id, resume=False)
    return ok(_serialize_run(run_row))


_STALE_QUEUED_AGE = timedelta(minutes=5)
_STALE_RUNNING_AGE = timedelta(minutes=45)


async def _sweep_stale_eval_runs(db: AsyncSession) -> None:
    """清扫因 Worker 重启或异常退出的僵死 queued / running 跑批。"""

    cutoff_queued = now() - _STALE_QUEUED_AGE
    cutoff_running = now() - _STALE_RUNNING_AGE
    active_rows = (
        (
            await db.execute(
                select(EvalRun).where(
                    EvalRun.status.in_([EvalRunStatus.QUEUED, EvalRunStatus.RUNNING])
                )
            )
        )
        .scalars()
        .all()
    )
    changed = False
    for row in active_rows:
        if row.status == EvalRunStatus.QUEUED and row.created_at < cutoff_queued:
            row.status = EvalRunStatus.FAILED
            row.error = "stale run swept: worker did not pick up queued task"
            row.finished_at = now()
            changed = True
        elif row.status == EvalRunStatus.RUNNING:
            ref_time = row.started_at or row.created_at
            if ref_time < cutoff_running:
                row.status = EvalRunStatus.FAILED
                row.error = "stale run swept: running task timed out"
                row.finished_at = now()
                changed = True
    if changed:
        await async_commit_now(db)


@router.get(
    "/eval/runs",
    response_model=ApiResponse[dict],
    summary="列出评测跑批记录（含题库版本指纹比对与失配标记）",
)
async def list_eval_runs(
    limit: int = 20,
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    await _sweep_stale_eval_runs(db)
    rows = (
        (await db.execute(select(EvalRun).order_by(EvalRun.created_at.desc()).limit(limit)))
        .scalars()
        .all()
    )
    meta_map = await _latest_dataset_meta_map(db, {r.dataset_id for r in rows})
    return ok(
        {
            "items": [
                _serialize_run(r, latest_dataset_meta=meta_map.get(r.dataset_id)) for r in rows
            ],
            "limit": limit,
        }
    )


@router.get(
    "/eval/runs/{run_id}",
    response_model=ApiResponse[dict],
    summary="查询单次评测跑批的状态、进度与汇总指标",
)
async def get_eval_run(
    run_id: str = PathParam(..., description="评测跑批 ID"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")
    meta_map = await _latest_dataset_meta_map(db, {row.dataset_id})
    return ok(_serialize_run(row, latest_dataset_meta=meta_map.get(row.dataset_id)))


@router.get(
    "/eval/compare",
    response_model=ApiResponse[dict],
    summary="双 Run 可比性校验与 Side-by-Side 指标对比",
)
async def compare_eval_runs(
    base_run_id: str = Query(..., min_length=1, description="基线 Run ID"),
    target_run_id: str = Query(..., min_length=1, description="目标 Run ID"),
    allow_cross_chunking: bool = Query(
        False, description="是否允许跨切块策略（size vs structure）对比"
    ),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    base_row = await db.get(EvalRun, base_run_id)
    if base_row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"基线评测跑批不存在：{base_run_id}")
    target_row = await db.get(EvalRun, target_run_id)
    if target_row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"目标评测跑批不存在：{target_run_id}")
    base_stage_cases = await load_stage_cases_for_compare(db, base_run_id)
    target_stage_cases = await load_stage_cases_for_compare(db, target_run_id)
    result = await asyncio.to_thread(
        compare_runs,
        base_row,
        target_row,
        allow_cross_chunking=allow_cross_chunking,
        base_stage_cases=base_stage_cases or None,
        target_stage_cases=target_stage_cases or None,
    )
    return ok(result.to_dict())


@router.post(
    "/eval/runs/{run_id}/baseline",
    response_model=ApiResponse[dict],
    summary="将指定评测 Run 设为当前评测集基线",
)
async def set_eval_run_baseline(
    run_id: str = PathParam(..., description="评测跑批 ID"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")

    siblings = (
        (await db.execute(select(EvalRun).where(EvalRun.dataset_id == row.dataset_id)))
        .scalars()
        .all()
    )
    for sibling in siblings:
        sibling.is_baseline = sibling.id == row.id
    row.is_baseline = True
    return ok(_serialize_run(row))


@router.post(
    "/eval/runs/{run_id}/resume",
    response_model=ApiResponse[dict],
    summary="从中断阶段续跑失败的评测任务（复用已完成阶段产物）",
)
async def resume_eval_run(
    run_id: str = PathParam(..., description="评测跑批 ID"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")
    if row.status != EvalRunStatus.FAILED:
        raise AppError(ErrorCode.PARAM_ERROR, f"仅失败状态的跑批支持续跑（当前：{row.status}）")

    row.status = EvalRunStatus.QUEUED
    row.error = None
    row.finished_at = None
    row.hatchet_run_id = None
    row.summary_metrics = None
    target_run_id = row.id
    await async_commit_now(db)
    await _dispatch_eval_run_and_persist_id(row, run_id=target_run_id, resume=True)
    return ok(_serialize_run(row))


class RerunStagesRequest(BaseModel):
    """按阶段单独重跑请求体（清除选定阶段磁盘缓存并复用其余已完成阶段产物）。"""

    stages: list[str] = Field(
        ..., min_length=1, description="要单独重跑的阶段列表（如 ['stage7']）"
    )


@router.post(
    "/eval/runs/{run_id}/rerun-stages",
    response_model=ApiResponse[dict],
    summary="可选单独重跑某次标准评测的指定阶段（其余阶段复用磁盘缓存，不重复烧额度）",
)
async def rerun_eval_run_stages(
    body: RerunStagesRequest,
    run_id: str = PathParam(..., description="评测跑批 ID"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")
    if row.status in (EvalRunStatus.QUEUED, EvalRunStatus.RUNNING):
        raise AppError(
            ErrorCode.PARAM_ERROR,
            f"运行中或排队中的评测任务不可重跑阶段（当前：{row.status}）",
        )
    if row.run_type == EvalRunType.SUITE_R:
        raise AppError(ErrorCode.PARAM_ERROR, "Suite R 评测暂不支持按检索阶段单独重跑")

    try:
        requested_stages = list(parse_stage_selection(body.stages))
    except ValueError as exc:
        raise AppError(ErrorCode.PARAM_ERROR, str(exc)) from exc

    planned_stages = [str(s) for s in (row.stages or [])]
    invalid_stages = [s for s in requested_stages if s not in planned_stages]
    if invalid_stages:
        raise AppError(
            ErrorCode.PARAM_ERROR,
            f"阶段 {', '.join(invalid_stages)} 不在当前跑批计划内（已有：{', '.join(planned_stages)}）",
        )

    await delete_eval_cases_for_stages(db, run_id, requested_stages)
    requested_set = set(requested_stages)
    preserved_summary: dict[str, Any] | None = None
    if isinstance(row.summary_metrics, dict):
        kept_details = [
            entry
            for entry in (row.summary_metrics.get("stages_detail") or [])
            if isinstance(entry, dict) and str(entry.get("stage") or "") not in requested_set
        ]
        if kept_details:
            preserved_summary = {"stages_detail": kept_details, "partial": True}

    row.status = EvalRunStatus.QUEUED
    row.error = None
    row.finished_at = None
    row.hatchet_run_id = None
    row.summary_metrics = preserved_summary
    target_run_id = row.id
    await async_commit_now(db)
    await _dispatch_eval_run_and_persist_id(row, run_id=target_run_id, resume=True)
    return ok(_serialize_run(row))


@router.delete(
    "/eval/runs/{run_id}",
    response_model=ApiResponse[dict],
    summary="删除一条标准指标评测跑批记录及其逐题明细（运行中或排队中不可删）",
)
async def delete_eval_run(
    run_id: str = PathParam(..., description="评测跑批 ID"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")
    if row.status in (EvalRunStatus.QUEUED, EvalRunStatus.RUNNING):
        raise AppError(
            ErrorCode.PARAM_ERROR,
            "运行中或排队中的评测任务不可删除，请先中断后再删",
        )

    await delete_eval_cases_for_run(db, run_id)
    await db.delete(row)
    return ok({"run_id": run_id, "deleted": True})


@router.post(
    "/eval/runs/{run_id}/cancel",
    response_model=ApiResponse[dict],
    summary="中断排队中或运行中的评测跑批",
)
async def cancel_eval_run(
    run_id: str = PathParam(..., description="评测跑批 ID"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[dict]:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")
    if row.status not in (EvalRunStatus.QUEUED, EvalRunStatus.RUNNING):
        raise AppError(ErrorCode.PARAM_ERROR, f"仅排队或运行中的跑批可中断（当前：{row.status}）")

    row.status = EvalRunStatus.FAILED
    row.error = "cancelled by admin"
    row.finished_at = now()
    target_run_id = row.id
    target_hatchet_run_id = row.hatchet_run_id
    if target_hatchet_run_id:
        tx.after_commit(lambda: _cancel_eval_run_safely(target_run_id, target_hatchet_run_id))
    return ok(_serialize_run(row))


@router.get(
    "/eval/runs/{run_id}/report",
    response_model=None,
    summary="导出单次评测 Run 的 Markdown 证据报告（含逐项 CLI 复现命令）",
)
async def get_eval_run_report(
    run_id: str = PathParam(..., description="评测跑批 ID"),
    download: bool = Query(False, description="为 true 时以 text/markdown 附件直接下载"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict] | Response:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")
    markdown = render_run_report(row)
    filename = f"eval-report-{run_id}.md"
    if download:
        return Response(
            content=markdown,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return ok({"run_id": run_id, "filename": filename, "report": markdown, "content": markdown})


def _spans_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_end > b_start and b_end > a_start


async def _load_single_question_meta(
    db: AsyncSession, dataset_id: str | None, case_id: str
) -> dict[str, Any] | None:
    """仅查找单道题的 ``{query, relevant, trap}``，避免整套题库重复展开。"""

    if not dataset_id:
        return None
    raw_questions: list[dict[str, Any]] = []
    ds_row = await db.get(EvalDataset, dataset_id)
    if ds_row is not None and isinstance(ds_row.payload_json, dict):
        raw_questions = [
            q for q in (ds_row.payload_json.get("questions") or []) if isinstance(q, dict)
        ]
    if not raw_questions:
        spec = get_builtin_dataset(dataset_id)
        if spec is not None and spec.questions_path.is_file():
            try:
                raw = json.loads(spec.questions_path.read_text(encoding="utf-8"))
                raw_questions = [q for q in (raw.get("questions") or []) if isinstance(q, dict)]
            except (ValueError, OSError):
                raw_questions = []
    for q in raw_questions:
        if str(q.get("id") or "") == case_id:
            return {
                "query": str(q.get("query") or q.get("question") or ""),
                "relevant": [sp for sp in (q.get("relevant") or []) if isinstance(sp, dict)],
                "trap": [sp for sp in (q.get("trap") or []) if isinstance(sp, dict)],
            }
    return None


def _collect_standard_case_doc_stems(
    case: dict[str, Any], relevant_spans: list[dict[str, Any]]
) -> set[str]:
    """收集单道标准评测题涉及的全部源文档 stem（通常 1~5 篇）。"""

    stems: set[str] = set()
    for sp in relevant_spans:
        doc = str(sp.get("document") or "").strip()
        if doc:
            stems.add(doc)
    for sp in case.get("expected") or []:
        if isinstance(sp, dict) and sp.get("document"):
            stems.add(str(sp["document"]).strip())
    for ch in case.get("returned") or []:
        if isinstance(ch, dict) and ch.get("document"):
            stems.add(str(ch["document"]).strip())
    decomp = case.get("decomposition")
    if isinstance(decomp, dict):
        for sr in decomp.get("sub_results") or []:
            if isinstance(sr, dict):
                for ch in sr.get("chunks") or []:
                    if isinstance(ch, dict) and ch.get("document"):
                        stems.add(str(ch["document"]).strip())
    research = case.get("research")
    if isinstance(research, dict):
        for hop in research.get("hops") or []:
            if isinstance(hop, dict):
                for hq in hop.get("queries") or []:
                    if isinstance(hq, dict):
                        for ch in hq.get("chunks") or []:
                            if isinstance(ch, dict) and ch.get("document"):
                                stems.add(str(ch["document"]).strip())
    return stems


def _enrich_single_standard_case(
    case: dict[str, Any],
    *,
    qmeta: dict[str, Any] | None,
    corpus_texts: dict[str, str],
) -> dict[str, Any]:
    """为 L2 单题详情动态注入 ``expected[*].preview``、``hit_status`` 与 chunk ``excerpt``。"""

    relevant_spans: list[dict[str, Any]] = []
    trap_spans: list[dict[str, Any]] = []
    if qmeta:
        if not case.get("query"):
            case["query"] = qmeta["query"]
        relevant_spans = list(qmeta.get("relevant") or [])
        trap_spans = list(qmeta.get("trap") or [])
        expected_view: list[dict[str, Any]] = []
        for sp in relevant_spans:
            doc_name = str(sp.get("document") or "")
            expected_view.append(
                {
                    "document": doc_name,
                    "heading_path": sp.get("heading_path") or sp.get("section") or "",
                    "start": sp.get("start"),
                    "end": sp.get("end"),
                    "preview": slice_text_excerpt(
                        corpus_texts.get(doc_name), sp.get("start"), sp.get("end"), max_len=320
                    ),
                }
            )
        if expected_view:
            case["expected"] = expected_view
    elif isinstance(case.get("expected"), list):
        enriched_exp: list[dict[str, Any]] = []
        for sp in case["expected"]:
            if not isinstance(sp, dict):
                continue
            doc_name = str(sp.get("document") or "")
            enriched_exp.append(
                {
                    **sp,
                    "preview": slice_text_excerpt(
                        corpus_texts.get(doc_name), sp.get("start"), sp.get("end"), max_len=320
                    ),
                }
            )
        case["expected"] = enriched_exp

    def _enrich_chunk(ch: dict[str, Any]) -> dict[str, Any]:
        item = dict(ch)
        doc_name = str(item.get("document") or "")
        c_start = item.get("start")
        c_end = item.get("end")
        hit_status = "miss"
        if isinstance(c_start, int) and isinstance(c_end, int):
            if any(
                str(sp.get("document") or "") == doc_name
                and isinstance(sp.get("start"), int)
                and isinstance(sp.get("end"), int)
                and _spans_overlap(c_start, c_end, sp["start"], sp["end"])
                for sp in relevant_spans
            ):
                hit_status = "hit"
            elif any(
                str(sp.get("document") or "") == doc_name
                and isinstance(sp.get("start"), int)
                and isinstance(sp.get("end"), int)
                and _spans_overlap(c_start, c_end, sp["start"], sp["end"])
                for sp in trap_spans
            ):
                hit_status = "trap"
        item["hit_status"] = hit_status
        item["excerpt"] = slice_text_excerpt(
            corpus_texts.get(doc_name), c_start, c_end, max_len=500
        )
        return item

    if isinstance(case.get("returned"), list):
        case["returned"] = [_enrich_chunk(ch) for ch in case["returned"] if isinstance(ch, dict)]

    decomp_obj = case.get("decomposition")
    if isinstance(decomp_obj, dict) and isinstance(decomp_obj.get("sub_results"), list):
        for sr in decomp_obj["sub_results"]:
            if isinstance(sr, dict) and isinstance(sr.get("chunks"), list):
                sr["chunks"] = [_enrich_chunk(ch) for ch in sr["chunks"] if isinstance(ch, dict)]

    research_obj = case.get("research")
    if isinstance(research_obj, dict) and isinstance(research_obj.get("hops"), list):
        for hop in research_obj["hops"]:
            if isinstance(hop, dict) and isinstance(hop.get("queries"), list):
                for hq in hop["queries"]:
                    if isinstance(hq, dict) and isinstance(hq.get("chunks"), list):
                        hq["chunks"] = [
                            _enrich_chunk(ch) for ch in hq["chunks"] if isinstance(ch, dict)
                        ]
    return case


def _merge_ordered_stages(planned: list[str], executed: list[str]) -> list[str]:
    ordered: list[str] = []
    for st in (*planned, *executed):
        s_str = str(st).strip()
        if s_str and s_str not in ordered:
            ordered.append(s_str)
    return ordered


@router.get(
    "/eval/runs/{run_id}/cases",
    response_model=ApiResponse[dict],
    summary="L1 分页查询标准阶梯评测指定阶段的轻量逐题摘要（不读 detail_json 与语料正文）",
)
async def get_eval_run_cases(
    run_id: str = PathParam(..., description="评测跑批 ID"),
    stage: str | None = Query(None, description="可选：指定列表视角阶段（默认最新已落库阶段）"),
    page: int = Query(1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(20, ge=1, le=100, description="每页条数（默认 20，最大 100）"),
    q: str = Query("", description="关键字（匹配题号、问句、题型、能力切片）"),
    type: str = Query("all", description="按题型筛选（all 表示全部）"),
    status: str = Query(
        "all",
        pattern="^(all|miss|partial|full|trap|error)$",
        description="按命中状态筛选：all / miss / partial / full / trap / error",
    ),
    sort: str = Query(
        "default",
        pattern="^(default|rr_asc|hit_asc|ndcg_asc|latency_desc|tokens_desc)$",
        description="排序方式",
    ),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")

    planned = (
        ["suite_r"]
        if row.run_type == EvalRunType.SUITE_R
        else [str(s) for s in (row.stages or []) if s]
    )
    executed = await list_eval_case_stages(db, run_id)
    stages = _merge_ordered_stages(planned, executed)
    executed_ordered = [s for s in stages if s in set(executed)]

    if stage and stage.strip():
        active_stage: str | None = stage.strip()
    elif executed_ordered:
        active_stage = executed_ordered[-1]
    elif stages:
        active_stage = stages[-1]
    else:
        active_stage = None

    if not active_stage:
        page_data: dict[str, Any] = {
            "items": [],
            "total": 0,
            "filtered_total": 0,
            "page": page,
            "page_size": page_size,
            "type_options": [],
        }
    else:
        page_data = await list_eval_cases_page(
            db,
            run_id,
            active_stage,
            page=page,
            page_size=page_size,
            q=q,
            case_type=type,
            status=status,
            sort=sort,
        )

    return ok(
        {
            "run_id": run_id,
            "dataset_id": row.dataset_id,
            "stages": stages,
            "executed_stages": executed_ordered,
            "active_stage": active_stage,
            **page_data,
        }
    )


@router.get(
    "/eval/runs/{run_id}/cases/{case_id}",
    response_model=ApiResponse[dict],
    summary="L2/L3 按需读取单道标准评测题在指定阶段的完整详情、跨阶段分数与动态正文预览",
)
async def get_eval_run_case_detail_route(
    run_id: str = PathParam(..., description="评测跑批 ID"),
    case_id: str = PathParam(..., description="题目 ID"),
    stage: str = Query(..., min_length=1, description="目标阶段（如 stage0 ~ stage7 / suite_r）"),
    include_cross_scores: bool = Query(
        True, description="是否附带该题跨阶段轻量分数行（题内切换阶段时传 false）"
    ),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")

    target_stage = stage.strip()
    case_row = await get_eval_case_detail(db, run_id, target_stage, case_id)
    if case_row is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"该题在阶段 {target_stage} 下暂无落库明细：{case_id}",
        )

    case_dict = serialize_eval_case_full(case_row)
    qmeta = await _load_single_question_meta(db, row.dataset_id, case_id)
    stems = _collect_standard_case_doc_stems(
        case_dict, list(qmeta.get("relevant") or []) if qmeta else []
    )
    corpus_texts = (
        await asyncio.to_thread(load_corpus_docs_for_case, row.dataset_id, stems) if stems else {}
    )
    enriched = _enrich_single_standard_case(case_dict, qmeta=qmeta, corpus_texts=corpus_texts)

    planned = (
        ["suite_r"]
        if row.run_type == EvalRunType.SUITE_R
        else [str(s) for s in (row.stages or []) if s]
    )
    cross_scores = (
        await list_cross_stage_scores(db, run_id, case_id, planned_stages=planned)
        if include_cross_scores
        else None
    )
    return ok(
        {
            "run_id": run_id,
            "dataset_id": row.dataset_id,
            "case_id": case_id,
            "stage": target_stage,
            "case": enriched,
            "cross_stage_scores": cross_scores,
        }
    )
