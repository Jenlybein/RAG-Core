"""控制面「旁证跑批」接口（``/console/eval/side-evidence``，#109）。

两条端点，一条启动、一条查状态。分开放是因为**触发成功不等于跑批成功**：一分钟级的
跑批不该挂在 HTTP 请求上，所以这里只投递任务并立刻返回 ``run_id``，真正的结论写在
run 目录的 ``status.json`` 里（由 Worker 落地，见 :mod:`app.tasks.side_evidence`）。

三条边界与瀑布那条同源：

- 走 ``get_console_admin``：第 13 步起语义评测是平台自检，只出现在管理员后台；
  跑批身份固定为评测语料所属的开发租户，不引入「选择租户」的交互。
- ``run_id`` 只接受本服务生成的形状（``YYYYMMDDTHHMMSSZ``），因为它会拼进文件路径：
  放行任意字符串等于把「读哪个文件」交给调用方。
- 状态文件不存在时回 ``queued`` 而不是 404：任务可能还在队列里，这既不是「没有这次跑
  批」也不是「跑完了」。
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import structlog
from fastapi import APIRouter, Body, Depends, Path as PathParam, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.console_deps import get_console_admin, require_console_admin_write
from app.core.config import settings
from app.core.console_auth import ConsoleIdentity
from app.core.exceptions import AppError, ErrorCode
from app.db.async_session import get_async_db, get_async_transaction
from app.db.base import now
from app.db.session_factory import async_session_factory
from app.db.transaction import AsyncTransaction, async_commit_now, async_transaction
from app.eval.budget import estimate_ladder_budget, estimate_suite_r_budget
from app.eval.compare import compare_runs, load_stage_details_from_disk, render_run_report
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
from app.schemas.common import ApiResponse, ok
from app.services.eval_dispatch import (
    cancel_eval_run as cancel_dispatched_eval_run,
    enqueue_eval_run,
)
from app.services.eval_manifest import REPO_ROOT
from app.services.side_evidence import (
    RAGAS_ENDPOINTS,
    normalize_ragas_endpoints,
    write_status as write_side_evidence_status,
)
from app.services.side_evidence_dispatch import enqueue_side_evidence
from app.services.side_evidence_run import new_run_id

router = APIRouter(prefix="/console", tags=["console"])
logger = structlog.get_logger(__name__)

#: 服务自己生成的 run_id 形状。校验它不是洁癖：它会拼进 ``eval/runs/`` 的路径。
_RUN_ID = re.compile(r"^\d{8}T\d{6}Z$")

#: 跑批产物的根目录，**锚在仓库根**而不是进程 cwd。
#:
#: 这个路径不是只在本地用：触发端算出 ``out_dir`` 后随任务投递给 Worker，由**另一个进程**
#: 去写 ``status.json``。如果两边都用相对路径，Worker 从别的目录启动时就会写到别处——而
#: 触发端随后去读自己的相对路径，看到的是「任务一直 running」。锚死之后传给 Worker 的
#: 是绝对路径，两边指的是同一个地方。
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
) -> ApiResponse[dict]:
    """投递一次 RAGAS 语义评测并立刻返回 ``run_id``；结果以 ``status.json`` 为准。"""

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
    out_dir = RUNS_ROOT / run_id
    # 投递前先原子落盘 queued 状态，确保历史列表立刻可见新任务且切页/刷新可自动挂接
    await asyncio.to_thread(
        write_side_evidence_status,
        out_dir=out_dir,
        run_id=run_id,
        status="queued",
        error=None,
        judge_model=None,
        tenant_id=settings.DEV_TENANT_ID,
        progress={"done": 0, "total": 0, "current_endpoint": endpoints[0] if endpoints else None},
        dataset_id=dataset_id,
        query_variant=effective_variant,
        endpoints=endpoints,
    )
    await enqueue_side_evidence(
        run_id=run_id,
        out_dir=str(out_dir),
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
            "note": "RAGAS 语义评测为非阻断体检；结果以 status.json 为准（Worker 繁忙时先排队）",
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


def _read_status(run_dir: Path) -> dict | None:
    """读一个 run 目录的 ``status.json``；没有 / 读坏都返回 ``None``（按「还没落地」处理）。"""

    path = run_dir / "status.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def _read_results_payload(run_dir: Path) -> dict[str, Any]:
    path = run_dir / "results.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def _summary_of(run_dir: Path) -> dict | None:
    return _read_results_payload(run_dir).get("summary")


@router.get(
    "/eval/side-evidence",
    response_model=ApiResponse[dict],
    summary="最近若干次 RAGAS 语义评测跑批（含题库版本指纹与检索策略）",
)
def list_side_evidence_runs(
    limit: int = 10,
    identity: ConsoleIdentity = Depends(get_console_admin),
) -> ApiResponse[dict]:
    if not RUNS_ROOT.is_dir():
        return ok({"items": [], "limit": limit})

    items: list[dict[str, Any]] = []
    for run_dir in sorted(
        (p for p in RUNS_ROOT.iterdir() if p.is_dir() and _RUN_ID.match(p.name)),
        key=lambda p: p.name,
        reverse=True,
    ):
        if len(items) >= limit:
            break
        status = _read_status(run_dir) or {}
        results = _read_results_payload(run_dir)
        raw_eps = status.get("endpoints") or results.get("endpoints")
        qv = status.get("query_variant") or results.get("query_variant")
        endpoints = normalize_ragas_endpoints(
            endpoints=raw_eps if isinstance(raw_eps, list) else None,
            query_variant=qv,
        )
        raw_detail = results.get("endpoints_detail")
        endpoints_summary: list[dict[str, Any]] = []
        if isinstance(raw_detail, list):
            for entry in raw_detail:
                if not isinstance(entry, dict):
                    continue
                ep_sum = entry.get("summary") or {}
                endpoints_summary.append(
                    {
                        "endpoint": entry.get("endpoint"),
                        "context_precision": ep_sum.get("context_precision"),
                        "context_recall": ep_sum.get("context_recall"),
                        "faithfulness": ep_sum.get("faithfulness"),
                        "answer_relevancy": ep_sum.get("answer_relevancy"),
                        "scored": ep_sum.get("scored"),
                        "count": ep_sum.get("count"),
                    }
                )
        items.append(
            {
                "run_id": run_dir.name,
                "status": status.get("status", "queued"),
                "judge_model": status.get("judge_model") or results.get("judge_model"),
                "error": status.get("error"),
                "progress": status.get("progress"),
                "summary": results.get("summary"),
                "has_report": (run_dir / "report.md").is_file(),
                "dataset_id": status.get("dataset_id") or results.get("dataset_id"),
                "dataset_version": status.get("dataset_version") or results.get("dataset_version"),
                "dataset_fingerprint": status.get("dataset_fingerprint")
                or results.get("dataset_fingerprint"),
                "query_variant": qv,
                "endpoints": endpoints,
                "endpoints_summary": endpoints_summary,
            }
        )
    return ok({"items": items, "limit": limit})


@router.get(
    "/eval/side-evidence/{run_id}/report",
    response_model=ApiResponse[dict],
    summary="读一次 RAGAS 语义评测跑批的报告原文（Markdown 文本）",
)
def read_side_evidence_report(
    run_id: str = PathParam(..., description="触发时返回的 run_id"),
    identity: ConsoleIdentity = Depends(get_console_admin),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        return ok({"run_id": run_id, "report": None})

    run_dir = RUNS_ROOT / run_id
    path = run_dir / "report.md"
    if not path.is_file():
        return ok({"run_id": run_id, "report": None})
    return ok({"run_id": run_id, "report": path.read_text(encoding="utf-8")})


@router.get(
    "/eval/side-evidence/{run_id}/chunk-excerpts",
    response_model=ApiResponse[dict],
    summary="按需从评测知识库回表读取 RAGAS 跑批检出 chunk 的正文预览（不写 results.json）",
)
async def read_side_evidence_chunk_excerpts(
    run_id: str = PathParam(..., description="触发时返回的 run_id"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        return ok({"run_id": run_id, "excerpts": {}})

    run_dir = RUNS_ROOT / run_id
    results = await asyncio.to_thread(_read_results_payload, run_dir)
    chunk_ids: set[str] = set()

    def _collect(cases_obj: Any) -> None:
        if not isinstance(cases_obj, list):
            return
        for c in cases_obj:
            if not isinstance(c, dict):
                continue
            for ch in c.get("retrieved_chunks") or []:
                if isinstance(ch, dict) and ch.get("chunk_id"):
                    chunk_ids.add(str(ch["chunk_id"]))
            trace = c.get("retrieval_trace")
            if isinstance(trace, dict):
                for sr in trace.get("sub_results") or []:
                    if isinstance(sr, dict):
                        for ch in sr.get("chunks") or []:
                            if isinstance(ch, dict) and ch.get("chunk_id"):
                                chunk_ids.add(str(ch["chunk_id"]))
                for hop in trace.get("hops") or []:
                    if isinstance(hop, dict):
                        for q_entry in hop.get("queries") or []:
                            if isinstance(q_entry, dict):
                                for ch in q_entry.get("chunks") or []:
                                    if isinstance(ch, dict) and ch.get("chunk_id"):
                                        chunk_ids.add(str(ch["chunk_id"]))

    _collect(results.get("cases"))
    for ep in results.get("endpoints_detail") or []:
        if isinstance(ep, dict):
            _collect(ep.get("cases"))

    if not chunk_ids:
        return ok({"run_id": run_id, "excerpts": {}})

    from app.models.chunk import Chunk

    excerpts: dict[str, str] = {}
    rows = (
        await db.execute(select(Chunk.id, Chunk.content).where(Chunk.id.in_(list(chunk_ids))))
    ).all()
    for cid, content in rows:
        text = str(content or "").strip()
        excerpts[str(cid)] = text[:600] + ("…" if len(text) > 600 else "")
    return ok({"run_id": run_id, "excerpts": excerpts})


@router.delete(
    "/eval/side-evidence/{run_id}",
    response_model=ApiResponse[dict],
    summary="删除一条已完成/失败的 RAGAS 语义评测记录及其磁盘产物（运行中或排队中不可删）",
)
async def delete_side_evidence_run(
    run_id: str = PathParam(..., description="RAGAS 评测跑批 ID"),
    identity: ConsoleIdentity = Depends(get_console_admin),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        raise AppError(ErrorCode.PARAM_ERROR, f"无效的 RAGAS 跑批 ID：{run_id}")
    run_dir = RUNS_ROOT / run_id
    if not run_dir.is_dir():
        raise AppError(ErrorCode.NOT_FOUND, f"RAGAS 评测记录不存在：{run_id}")

    status_doc = await asyncio.to_thread(_read_status, run_dir) or {}
    cur_status = str(status_doc.get("status") or "queued").lower()
    if cur_status in ("queued", "running"):
        raise AppError(
            ErrorCode.PARAM_ERROR,
            "运行中或排队中的 RAGAS 评测任务不可删除，请等待执行完成",
        )

    await asyncio.to_thread(shutil.rmtree, run_dir)
    return ok({"run_id": run_id, "deleted": True})


@router.get(
    "/eval/side-evidence/{run_id}",
    response_model=ApiResponse[dict],
    summary="读一次 RAGAS 语义评测跑批的状态、四维汇总与逐题明细",
)
def side_evidence_status(
    run_id: str = PathParam(..., description="触发时返回的 run_id"),
    identity: ConsoleIdentity = Depends(get_console_admin),
) -> ApiResponse[dict]:
    if not _RUN_ID.match(run_id):
        return _queued(run_id)

    run_dir = RUNS_ROOT / run_id
    status = _read_status(run_dir)
    if status is None:
        return _queued(run_id)

    results = _read_results_payload(run_dir)
    raw_eps = status.get("endpoints") or results.get("endpoints")
    qv = status.get("query_variant") or results.get("query_variant")
    endpoints = normalize_ragas_endpoints(
        endpoints=raw_eps if isinstance(raw_eps, list) else None,
        query_variant=qv,
    )
    cases_list = results.get("cases") if isinstance(results.get("cases"), list) else []
    raw_detail = results.get("endpoints_detail")
    if isinstance(raw_detail, list) and raw_detail:
        endpoints_detail = raw_detail
    elif results.get("summary") is not None:
        endpoints_detail = [
            {
                "endpoint": endpoints[0],
                "summary": results.get("summary"),
                "cases": cases_list,
            }
        ]
    else:
        endpoints_detail = []

    return ok(
        {
            "run_id": run_id,
            "status": status.get("status", "queued"),
            "judge_model": status.get("judge_model") or results.get("judge_model"),
            "error": status.get("error"),
            "summary": results.get("summary"),
            "report_path": str(run_dir / "report.md")
            if (run_dir / "report.md").is_file()
            else None,
            "progress": status.get("progress"),
            "dataset_id": status.get("dataset_id") or results.get("dataset_id"),
            "dataset_version": status.get("dataset_version") or results.get("dataset_version"),
            "dataset_fingerprint": status.get("dataset_fingerprint")
            or results.get("dataset_fingerprint"),
            "query_variant": qv,
            "endpoints": endpoints,
            "endpoints_detail": endpoints_detail,
            "cases": cases_list,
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
    if summary_metrics is None and row.stages and row.run_type != EvalRunType.SUITE_R:
        partial_details = load_stage_details_from_disk(
            row.id, list(row.stages or ()), row.artifact_path
        )
        if partial_details:
            summary_metrics = {"stages_detail": partial_details, "partial": True}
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
    result = await asyncio.to_thread(
        compare_runs,
        base_row,
        target_row,
        allow_cross_chunking=allow_cross_chunking,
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

    run_dir = EVAL_SUBSYSTEM_RUNS_ROOT / run_id
    for st in requested_stages:
        stage_dir = run_dir / st
        if stage_dir.is_dir():
            await asyncio.to_thread(shutil.rmtree, stage_dir, True)

    row.status = EvalRunStatus.QUEUED
    row.error = None
    row.finished_at = None
    row.hatchet_run_id = None
    row.summary_metrics = None
    target_run_id = row.id
    await async_commit_now(db)
    await _dispatch_eval_run_and_persist_id(row, run_id=target_run_id, resume=True)
    return ok(_serialize_run(row))


@router.delete(
    "/eval/runs/{run_id}",
    response_model=ApiResponse[dict],
    summary="删除一条标准指标评测跑批记录及其落盘产物（运行中或排队中不可删）",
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

    await db.delete(row)
    run_dir = EVAL_SUBSYSTEM_RUNS_ROOT / run_id

    async def _purge_artifacts() -> None:
        if run_dir.is_dir():
            await asyncio.to_thread(shutil.rmtree, run_dir, True)

    tx.after_commit(_purge_artifacts)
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


def _load_stage_cases_from_disk(
    run_dir: Path, stage_names: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """从落盘产物 ``<run_dir>/<stage>/results.json`` 读取各阶段逐题明细（不含检索原文）。"""

    stages_cases: dict[str, list[dict[str, Any]]] = {}
    if not run_dir.is_dir():
        return stages_cases

    candidates = list(stage_names)
    if not candidates:
        candidates = sorted(
            p.name for p in run_dir.iterdir() if p.is_dir() and (p / "results.json").is_file()
        )
    else:
        for p in sorted(run_dir.iterdir()):
            if p.is_dir() and (p / "results.json").is_file() and p.name not in candidates:
                candidates.append(p.name)

    for stage in candidates:
        results_path = run_dir / stage / "results.json"
        if not results_path.is_file():
            continue
        try:
            payload = json.loads(results_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        raw_cases = payload.get("cases")
        if isinstance(raw_cases, list):
            stages_cases[stage] = [dict(c) for c in raw_cases if isinstance(c, dict)]
    return stages_cases


def _spans_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_end > b_start and b_end > a_start


def _load_corpus_text_map(dataset_id: str | None) -> dict[str, str]:
    """按评测集定位只读语料目录，返回 ``{doc_stem: 全文}``，用于动态切片预览（不落库、不进 results.json）。"""

    corpus_dir: Path | None = None
    if dataset_id:
        spec = get_builtin_dataset(dataset_id)
        if spec is not None and spec.corpus_dir.is_dir():
            corpus_dir = spec.corpus_dir
    if corpus_dir is None and DEFAULT_CORPUS_DIR.is_dir():
        corpus_dir = DEFAULT_CORPUS_DIR
    if corpus_dir is None:
        return {}

    texts: dict[str, str] = {}
    for p in corpus_dir.iterdir():
        if p.is_file() and p.suffix.lower() in (".md", ".txt"):
            try:
                texts[p.stem] = p.read_text(encoding="utf-8")
            except OSError:
                continue
    return texts


@router.get(
    "/eval/runs/{run_id}/cases",
    response_model=ApiResponse[dict],
    summary="读一次标准指标评测 Run 指定阶段的逐题明细（默认单阶段按需加载 + 全阶段轻量分数矩阵）",
)
async def get_eval_run_cases(
    run_id: str = PathParam(..., description="评测跑批 ID"),
    stage: str | None = Query(None, description="可选：指定返回哪一个阶段（默认返回最新阶段）"),
    include_all: bool = Query(
        False,
        description="是否一次返回所有阶段完整明细（默认 false，仅返回单阶段以降低响应体积）",
    ),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    row = await db.get(EvalRun, run_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"评测跑批不存在：{run_id}")

    # 1. 构建 question_id → {query, relevant, trap} 映射以补全题干与金标预期位置
    question_meta_map: dict[str, dict[str, Any]] = {}
    raw_questions: list[dict[str, Any]] = []
    ds_row = await db.get(EvalDataset, row.dataset_id) if row.dataset_id else None
    if ds_row is not None and isinstance(ds_row.payload_json, dict):
        raw_questions = [
            q for q in (ds_row.payload_json.get("questions") or []) if isinstance(q, dict)
        ]
    if not raw_questions and row.dataset_id:
        spec = get_builtin_dataset(row.dataset_id)
        if spec is not None and spec.questions_path.is_file():
            try:
                raw = json.loads(spec.questions_path.read_text(encoding="utf-8"))
                raw_questions = [q for q in (raw.get("questions") or []) if isinstance(q, dict)]
            except (ValueError, OSError):
                raw_questions = []

    for q in raw_questions:
        qid = str(q.get("id") or "")
        if not qid:
            continue
        question_meta_map[qid] = {
            "query": str(q.get("query") or q.get("question") or ""),
            "relevant": list(q.get("relevant") or []),
            "trap": list(q.get("trap") or []),
        }

    # 2. 优先从磁盘产物目录读各阶段 results.json；回退到 summary_metrics.stages_detail[*].cases
    planned_stages = [str(s) for s in (row.stages or [])]
    run_dir = EVAL_SUBSYSTEM_RUNS_ROOT / run_id
    stages_cases = await asyncio.to_thread(_load_stage_cases_from_disk, run_dir, planned_stages)

    if not stages_cases:
        sm = row.summary_metrics if isinstance(row.summary_metrics, dict) else {}
        for item in sm.get("stages_detail") or []:
            if not isinstance(item, dict):
                continue
            st_name = str(item.get("stage") or "")
            raw_cases = item.get("cases")
            if st_name and isinstance(raw_cases, list) and raw_cases:
                stages_cases[st_name] = [dict(c) for c in raw_cases if isinstance(c, dict)]

    # 3. 提取轻量全阶段分数矩阵（不带正文 excerpt，体积极小），供展开任意题目时立即渲染跨阶段对比表
    available_stages = list(stages_cases.keys())
    cross_stage_scores: dict[str, list[dict[str, Any]]] = {}
    for st_name, st_cases in stages_cases.items():
        for case in st_cases:
            qid = str(case.get("id") or "")
            if not qid:
                continue
            cross_stage_scores.setdefault(qid, []).append(
                {
                    "stage": st_name,
                    "hit_at_1": case.get("hit_at_1"),
                    "hit_at_k": case.get("hit_at_k"),
                    "full_hit_at_k": case.get("full_hit_at_k"),
                    "reciprocal_rank": case.get("reciprocal_rank"),
                    "ndcg_at_k": case.get("ndcg_at_k"),
                    "delivered_tokens": case.get("delivered_tokens"),
                    "latency_ms": case.get("latency_ms"),
                }
            )

    active_stage: str | None
    if stage and stage in stages_cases:
        target_stages = [stage]
        active_stage = stage
    elif include_all:
        target_stages = list(available_stages)
        active_stage = available_stages[-1] if available_stages else None
    else:
        active_stage = available_stages[-1] if available_stages else None
        target_stages = [active_stage] if active_stage else []

    filtered_cases = {st_name: stages_cases[st_name] for st_name in target_stages}

    # 4. 读取只读语料全文，仅对本次返回的阶段补全 query、金标位置与 chunk 正文预览
    corpus_texts = (
        await asyncio.to_thread(_load_corpus_text_map, row.dataset_id) if filtered_cases else {}
    )

    def _excerpt(doc_name: str, start: Any, end: Any, max_len: int = 500) -> str | None:
        full = corpus_texts.get(doc_name)
        if not full:
            return None
        try:
            s_idx = max(0, int(start))
            e_idx = min(len(full), int(end))
        except (TypeError, ValueError):
            return None
        if e_idx <= s_idx:
            return None
        snippet = full[s_idx:e_idx].strip()
        if len(snippet) > max_len:
            return snippet[:max_len] + "…"
        return snippet

    for st_cases in filtered_cases.values():
        for case in st_cases:
            qid = str(case.get("id") or "")
            qmeta = question_meta_map.get(qid)
            relevant_spans: list[dict[str, Any]] = []
            trap_spans: list[dict[str, Any]] = []
            if qmeta:
                if not case.get("query"):
                    case["query"] = qmeta["query"]
                relevant_spans = [sp for sp in qmeta["relevant"] if isinstance(sp, dict)]
                trap_spans = [sp for sp in qmeta["trap"] if isinstance(sp, dict)]
                expected_view: list[dict[str, Any]] = []
                for sp in relevant_spans:
                    doc_name = str(sp.get("document") or "")
                    expected_view.append(
                        {
                            "document": doc_name,
                            "heading_path": sp.get("heading_path") or sp.get("section") or "",
                            "start": sp.get("start"),
                            "end": sp.get("end"),
                            "preview": _excerpt(doc_name, sp.get("start"), sp.get("end"), 320),
                        }
                    )
                if expected_view:
                    case["expected"] = expected_view

            def _enrich_chunk_item(ch: dict[str, Any]) -> dict[str, Any]:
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
                if not item.get("excerpt"):
                    item["excerpt"] = _excerpt(doc_name, c_start, c_end, 500)
                return item

            returned_list = case.get("returned")
            if isinstance(returned_list, list):
                case["returned"] = [
                    _enrich_chunk_item(ch) for ch in returned_list if isinstance(ch, dict)
                ]

            decomp_obj = case.get("decomposition")
            if isinstance(decomp_obj, dict) and isinstance(decomp_obj.get("sub_results"), list):
                for sr in decomp_obj["sub_results"]:
                    if isinstance(sr, dict) and isinstance(sr.get("chunks"), list):
                        sr["chunks"] = [
                            _enrich_chunk_item(ch) for ch in sr["chunks"] if isinstance(ch, dict)
                        ]

            research_obj = case.get("research")
            if isinstance(research_obj, dict) and isinstance(research_obj.get("hops"), list):
                for hop in research_obj["hops"]:
                    if isinstance(hop, dict) and isinstance(hop.get("queries"), list):
                        for hq in hop["queries"]:
                            if isinstance(hq, dict) and isinstance(hq.get("chunks"), list):
                                hq["chunks"] = [
                                    _enrich_chunk_item(ch)
                                    for ch in hq["chunks"]
                                    if isinstance(ch, dict)
                                ]

    return ok(
        {
            "run_id": run_id,
            "dataset_id": row.dataset_id,
            "stages": available_stages,
            "active_stage": active_stage,
            "stages_cases": filtered_cases,
            "cross_stage_scores": cross_stage_scores,
        }
    )
