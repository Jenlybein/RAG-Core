"""Hatchet 原生异步阶梯评测任务（#231 / #296）：执行单阶段、渐进式阶梯或 Suite R 并实时更新进度。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import structlog
from hatchet_sdk import Context
from pydantic import BaseModel

from app.core.config import settings
from app.db.async_session import AsyncSessionLocal
from app.db.base import now
from app.db.transaction import async_commit_now
from app.hatchet_app import hatchet
from app.eval.dataset import EvalDataset, EvalQuestion, load_corpus
from app.eval.isolation import EvalIsolationBackend
from app.eval.ladder import compute_small2big_delta
from app.eval.registry import get_builtin_dataset, resolve_corpus_dir
from app.eval.runner import (
    DecomposeCallable,
    ResearchCallable,
    RetrieveCallable,
    StageRunResult,
    get_stage_spec,
    run_stage,
    stage_result_to_detail_dict,
)
from app.eval.scoring import AnswerUnit, ScoreSummary
from app.eval.suite_r import JudgeCallable, build_suite_r_cases_from_payload, run_suite_r
from app.models.eval_dataset import EvalDataset as EvalDatasetModel
from app.models.eval_run import EvalRun, EvalRunStatus, EvalRunType
from app.repositories.eval_case_repository import replace_stage_cases
from app.services.eval_manifest import REPO_ROOT

logger = structlog.get_logger(__name__)

#: 阶梯评测逐题归档目录，锚在仓库根。
EVAL_RUNS_ROOT = REPO_ROOT / "eval" / "runs" / "subsystem"


def _dataset_from_model(row: EvalDatasetModel) -> EvalDataset:
    payload = row.payload_json or {}
    questions: list[EvalQuestion] = []
    for item in payload.get("questions", []):
        relevant = tuple(
            AnswerUnit(
                document=str(entry["document"]),
                start=int(entry["start"]),
                end=int(entry["end"]),
                heading_path=str(entry.get("heading_path") or ""),
            )
            for entry in item.get("relevant", [])
        )
        trap = tuple(
            AnswerUnit(
                document=str(entry["document"]),
                start=int(entry["start"]),
                end=int(entry["end"]),
                heading_path=str(entry.get("heading_path") or ""),
            )
            for entry in item.get("trap", [])
        )
        questions.append(
            EvalQuestion(
                id=str(item["id"]),
                type=str(item["type"]),
                query=str(item["query"]),
                relevant=relevant,
                trap=trap,
                note=str(item.get("note") or ""),
                slice=str(item.get("slice") or ""),
            )
        )
    return EvalDataset(
        k=int(payload.get("k") or row.k),
        questions=tuple(questions),
        corpus_hash=row.corpus_hash or "",
    )


def _score_summary_from_dict(summary_raw: Mapping[str, Any]) -> ScoreSummary:
    ranking = summary_raw.get("ranking") or {}
    set_gate = summary_raw.get("set_gate") or {}
    volume = summary_raw.get("delivered_volume") or {}
    k_val = int(summary_raw.get("k") or 5)
    full_hit_raw = ranking.get("full_hit_at_k")
    if full_hit_raw is None:
        full_hit_raw = ranking.get(f"full_hit_at_{k_val}")
    ndcg_raw = ranking.get("ndcg_at_k")
    if ndcg_raw is None:
        ndcg_raw = ranking.get(f"ndcg_at_{k_val}")
    full_hit_per_1k_raw = volume.get("full_hit_per_1k_tokens")
    return ScoreSummary(
        count=int(summary_raw.get("count") or 0),
        total_cases=int(summary_raw.get("total_cases") or 0),
        k=k_val,
        hit_at_1=float(ranking.get("hit_at_1") or 0.0),
        hit_at_k=float(ranking.get("hit_at_k") or ranking.get(f"hit_at_{k_val}") or 0.0),
        full_hit_at_k=float(full_hit_raw) if full_hit_raw is not None else None,
        mrr=float(ranking.get("mrr") or 0.0),
        recall_at_k=float(ranking.get("recall_at_k") or ranking.get(f"recall_at_{k_val}") or 0.0),
        ndcg_at_k=float(ndcg_raw) if ndcg_raw is not None else None,
        cp_at_k=float(set_gate.get("cp_at_k") or set_gate.get(f"cp_at_{k_val}") or 0.0),
        cr_at_k=float(set_gate.get("cr_at_k") or set_gate.get(f"cr_at_{k_val}") or 0.0),
        cp_denominator_note=str(
            set_gate.get("cp_denominator_note") or "unique_returned_chunks_in_top_k"
        ),
        cr_denominator_note=str(set_gate.get("cr_denominator_note") or "golden_answer_units_count"),
        avg_delivered_chars=float(volume.get("avg_delivered_chars") or 0.0),
        avg_delivered_tokens=float(volume.get("avg_delivered_tokens") or 0.0),
        full_hit_per_1k_tokens=(
            float(full_hit_per_1k_raw) if full_hit_per_1k_raw is not None else None
        ),
        excluded_counts=dict(summary_raw.get("excluded_counts") or {}),
        by_type=dict(summary_raw.get("by_type") or {}),
        by_slice=dict(summary_raw.get("by_slice") or {}),
        absent_report=dict(summary_raw.get("absent_report") or {}),
        trap_report=dict(summary_raw.get("trap_report") or {}),
        intent_gate_report=dict(summary_raw.get("intent_gate_report") or {}),
    )


def _stage_result_from_detail_dict(
    entry: Mapping[str, Any], *, dataset_id: str
) -> StageRunResult | None:
    """续跑/单阶段重跑时从 ``eval_runs.summary_metrics.stages_detail`` 恢复已完成阶段（零读盘）。"""

    stage_key = str(entry.get("stage") or "").strip()
    if not stage_key:
        return None
    try:
        spec = get_stage_spec(stage_key)
        summary_raw = entry.get("summary") or {}
        if not isinstance(summary_raw, Mapping):
            return None
        summary = _score_summary_from_dict(summary_raw)
        delivered_raw = entry.get("delivered_summary")
        delivered_summary = (
            _score_summary_from_dict(delivered_raw) if isinstance(delivered_raw, Mapping) else None
        )
        delivered_metrics = (
            dict(entry["delivered_metrics"])
            if isinstance(entry.get("delivered_metrics"), Mapping)
            else None
        )
        operational = dict(entry.get("operational") or {})
        raw_rm = entry.get("research_metrics") or operational.get("research_metrics")
        research_metrics = dict(raw_rm) if isinstance(raw_rm, Mapping) else None
        env_data = dict(entry.get("environment") or {})
        return StageRunResult(
            stage=spec.stage,
            stage_name=str(entry.get("stage_name") or spec.name),
            dataset_id=dataset_id,
            split_strategy=str(entry.get("split_strategy") or spec.split_strategy),
            prepared_scope=None,
            summary=summary,
            case_scores=(),
            operational=operational,
            environment=env_data,
            output_dir=None,
            delivered_summary=delivered_summary,
            delivered_metrics=delivered_metrics,
            research_metrics=research_metrics,
        )
    except (ValueError, KeyError, TypeError) as exc:
        logger.warning(
            "failed to restore stage result from db summary_metrics",
            stage=stage_key,
            error=str(exc),
        )
        return None


def _load_completed_stage_result(
    stage_dir: Path, stage_key: str, *, dataset_id: str
) -> StageRunResult | None:
    """续跑时从磁盘归档恢复已完成阶段的结果，避免重复调用模型。"""

    results_path = stage_dir / "results.json"
    if not results_path.is_file():
        return None
    try:
        payload = json.loads(results_path.read_text(encoding="utf-8"))
        summary_raw = payload.get("summary") or {}
        spec = get_stage_spec(stage_key)
        summary = _score_summary_from_dict(summary_raw)
        delivered_raw = payload.get("delivered_summary")
        delivered_summary = (
            _score_summary_from_dict(delivered_raw) if isinstance(delivered_raw, Mapping) else None
        )
        delivered_metrics = (
            dict(payload["delivered_metrics"])
            if isinstance(payload.get("delivered_metrics"), Mapping)
            else None
        )
        operational = dict(payload.get("operational") or {})
        raw_rm = payload.get("research_metrics") or operational.get("research_metrics")
        research_metrics = dict(raw_rm) if isinstance(raw_rm, Mapping) else None
        env_path = stage_dir / "environment.json"
        env_data = json.loads(env_path.read_text(encoding="utf-8")) if env_path.is_file() else {}
        return StageRunResult(
            stage=spec.stage,
            stage_name=spec.name,
            dataset_id=dataset_id,
            split_strategy=spec.split_strategy,
            prepared_scope=None,
            summary=summary,
            case_scores=(),
            operational=operational,
            environment=env_data,
            output_dir=stage_dir,
            delivered_summary=delivered_summary,
            delivered_metrics=delivered_metrics,
            research_metrics=research_metrics,
        )
    except (ValueError, OSError, KeyError, TypeError) as exc:
        logger.warning(
            "failed to load cached stage result for resume", stage=stage_key, error=str(exc)
        )
        return None


def _load_json_if_exists(path: Path) -> Any:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _format_eval_abort_error(operational: Mapping[str, Any], *, stage: str | None = None) -> str:
    """构造完全脱敏的上游致命错熔断错误摘要（供 EvalRun.error 落盘与告警）。"""

    parts: list[str] = []
    if stage:
        parts.append(f"stage={stage}")
    reason = operational.get("aborted_reason")
    if reason:
        parts.append(f"reason={reason}")
    provider = operational.get("fault_provider")
    if provider:
        parts.append(f"provider={provider}")
    capability = operational.get("fault_capability")
    if capability:
        parts.append(f"capability={capability}")
    upstream_code = operational.get("upstream_code")
    if upstream_code:
        parts.append(f"code={upstream_code}")
    detail = ", ".join(parts) if parts else "fatal upstream error"
    return f"上游模型致命错熔断（{detail}）"[:1000]


async def execute_eval_run(
    run_id: str,
    *,
    resume: bool = False,
    session_factory: Callable[[], Any] | None = None,
    isolation_backend: EvalIsolationBackend | None = None,
    retrieve_fn: RetrieveCallable | None = None,
    decompose_fn: DecomposeCallable | None = None,
    research_fn: ResearchCallable | None = None,
    judge_fn: JudgeCallable | None = None,
    corpus: Mapping[str, str] | None = None,
    output_root: Path | None = None,
) -> dict[str, Any]:
    """在 Worker 异步会话中执行单阶段、阶梯或 Suite R 评测并直写 PostgreSQL（ADR-0012，不写磁盘 JSON）。"""

    factory = session_factory or AsyncSessionLocal
    export_run_dir = (output_root / run_id) if output_root is not None else None

    async with factory() as db:
        run_row = await db.get(EvalRun, run_id)
        if run_row is None:
            logger.warning("eval run not found", run_id=run_id)
            return {"status": EvalRunStatus.FAILED, "run_id": run_id, "error": "eval run not found"}

        stages = [str(s) for s in (run_row.stages or ())]
        if not stages:
            run_row.status = EvalRunStatus.FAILED
            run_row.error = "stages 不能为空"
            run_row.finished_at = now()
            await async_commit_now(db)
            return {"status": EvalRunStatus.FAILED, "run_id": run_id}

        dataset_row = await db.get(EvalDatasetModel, run_row.dataset_id)
        if dataset_row is None:
            run_row.status = EvalRunStatus.FAILED
            run_row.error = f"评测集不存在: {run_row.dataset_id}"
            run_row.finished_at = now()
            await async_commit_now(db)
            return {"status": EvalRunStatus.FAILED, "run_id": run_id}

        is_suite_r = run_row.run_type == EvalRunType.SUITE_R
        dataset = _dataset_from_model(dataset_row)
        total_q = max(1, len(dataset.questions))
        suite_r_payload: dict[str, Any] = {}
        conditions: tuple[str, ...] = ()
        if is_suite_r:
            conditions = tuple(str(c).upper() for c in stages) or ("A", "B", "C")
            suite_r_payload = dict(dataset_row.payload_json or {})
            builtin_spec = get_builtin_dataset(run_row.dataset_id)
            if (
                builtin_spec is not None
                and builtin_spec.suite_r_cases_path is not None
                and not any(
                    isinstance(q, Mapping) and q.get("answer_points")
                    for q in (suite_r_payload.get("questions") or ())
                )
            ):
                suite_r_path = builtin_spec.suite_r_cases_path
                loaded_sr = await asyncio.to_thread(_load_json_if_exists, suite_r_path)
                if isinstance(loaded_sr, dict):
                    suite_r_payload = loaded_sr
            sr_q_count = len(suite_r_payload.get("questions") or ())
            total_steps = max(1, (sr_q_count or total_q) * len(conditions))
        else:
            total_steps = len(stages) * total_q

        run_row.status = EvalRunStatus.RUNNING
        run_row.started_at = now()
        run_row.error = None
        run_row.progress = {
            "done": 0,
            "total": total_steps,
            "current_stage": "suite_r" if is_suite_r else stages[0],
        }
        await async_commit_now(db)

        try:
            cfg = run_row.config_snapshot or {}
            if corpus is not None:
                resolved_corpus = corpus
            else:
                corpus_dir = resolve_corpus_dir(
                    run_row.dataset_id,
                    config_snapshot=cfg,
                    validation_stats=dataset_row.validation_stats or {},
                )
                resolved_corpus = await asyncio.to_thread(load_corpus, corpus_dir)

            if is_suite_r:
                dry_run = bool(cfg.get("dry_run", False))
                cases = build_suite_r_cases_from_payload(
                    suite_r_payload,
                    resolved_corpus,
                    conditions=conditions,
                    fallback_to_query=True,
                )
                sr_res = await run_suite_r(
                    cases,
                    resolved_corpus,
                    dataset_id=run_row.dataset_id,
                    conditions=conditions,
                    output_dir=export_run_dir,
                    judge_fn=judge_fn,
                    dry_run=dry_run,
                )
                if callable(getattr(db, "execute", None)):
                    await replace_stage_cases(db, run_id, "suite_r", sr_res.case_records)
                sr_summary_metrics: dict[str, Any] = {
                    "suite": "suite_r",
                    "conditions": list(sr_res.conditions),
                    "summary": sr_res.summary.to_dict(),
                    "operational": sr_res.operational,
                }
                if sr_res.operational.get("aborted"):
                    sr_summary_metrics["aborted"] = True
                    sr_summary_metrics["aborted_stage"] = "suite_r"
                    sr_summary_metrics["aborted_reason"] = sr_res.operational.get("aborted_reason")
                    sr_summary_metrics["fault_provider"] = sr_res.operational.get("fault_provider")
                    sr_summary_metrics["fault_capability"] = sr_res.operational.get(
                        "fault_capability"
                    )
                    sr_summary_metrics["upstream_code"] = sr_res.operational.get("upstream_code")
                    run_row.status = EvalRunStatus.FAILED
                    run_row.error = _format_eval_abort_error(sr_res.operational, stage="suite_r")
                    run_row.progress = {
                        "done": int(sr_res.operational.get("completed_cases") or 0),
                        "total": max(1, len(cases)),
                        "current_stage": "suite_r",
                    }
                    run_row.summary_metrics = sr_summary_metrics
                    run_row.artifact_path = None
                    run_row.finished_at = now()
                    await async_commit_now(db)
                    return {
                        "status": EvalRunStatus.FAILED,
                        "run_id": run_id,
                        "error": run_row.error,
                    }

                run_row.status = EvalRunStatus.OK
                run_row.progress = {
                    "done": len(cases),
                    "total": max(1, len(cases)),
                    "current_stage": None,
                }
                run_row.summary_metrics = sr_summary_metrics
                run_row.artifact_path = None
                run_row.finished_at = now()
                await async_commit_now(db)
                return {"status": EvalRunStatus.OK, "run_id": run_id}

            top_k = int(cfg.get("top_k") or dataset.k)
            min_overlap = float(cfg.get("min_overlap", 0.3))
            rebuild = bool(cfg.get("rebuild", False))

            query_map = {q.id: q.query for q in dataset.questions}
            prior_details_by_stage: dict[str, Mapping[str, Any]] = {}
            if resume and isinstance(run_row.summary_metrics, Mapping):
                for entry in run_row.summary_metrics.get("stages_detail") or ():
                    if isinstance(entry, Mapping) and entry.get("stage"):
                        prior_details_by_stage[str(entry["stage"])] = entry

            stage_results: list[StageRunResult] = []
            aborted_stage_res: StageRunResult | None = None
            for stage_idx, stage_key in enumerate(stages):
                base_done = stage_idx * total_q
                stage_dir = (export_run_dir / stage_key) if export_run_dir is not None else None
                if resume:
                    cached_res: StageRunResult | None = None
                    prior_entry = prior_details_by_stage.get(stage_key)
                    if prior_entry is not None:
                        cached_res = _stage_result_from_detail_dict(
                            prior_entry, dataset_id=run_row.dataset_id
                        )
                    elif stage_dir is not None:
                        cached_res = _load_completed_stage_result(
                            stage_dir, stage_key, dataset_id=run_row.dataset_id
                        )
                    if cached_res is not None and not cached_res.operational.get("aborted"):
                        stage_results.append(cached_res)
                        run_row.progress = {
                            "done": (stage_idx + 1) * total_q,
                            "total": total_steps,
                            "current_stage": stage_key,
                        }
                        await async_commit_now(db)
                        continue

                run_row.progress = {
                    "done": base_done,
                    "total": total_steps,
                    "current_stage": stage_key,
                }
                await async_commit_now(db)

                async def _on_progress(q_done: int, _q_total: int) -> None:
                    # 每 5 题或阶段末题落库一次，平衡实时性与写库开销；同时检测管理员中断信号
                    if q_done == _q_total or q_done % 5 == 0:
                        scalar_fn = getattr(db, "scalar", None)
                        if callable(scalar_fn):
                            from sqlalchemy import select as sa_select

                            latest_status = await scalar_fn(
                                sa_select(EvalRun.status).where(EvalRun.id == run_id)
                            )
                            if latest_status == EvalRunStatus.FAILED:
                                raise RuntimeError("run cancelled by admin")
                        run_row.progress = {
                            "done": base_done + q_done,
                            "total": total_steps,
                            "current_stage": stage_key,
                        }
                        await async_commit_now(db)
                    else:
                        run_row.progress = {
                            "done": base_done + q_done,
                            "total": total_steps,
                            "current_stage": stage_key,
                        }

                use_eval_concurrency = (
                    retrieve_fn is None and decompose_fn is None and research_fn is None
                )
                stage_concurrency = (
                    max(1, int(getattr(settings, "EVAL_CONCURRENCY", 4)))
                    if use_eval_concurrency
                    else 1
                )

                res = await run_stage(
                    stage_key,
                    dataset,
                    resolved_corpus,
                    dataset_id=run_row.dataset_id,
                    tenant_id=settings.DEV_TENANT_ID,
                    top_k=top_k,
                    min_overlap=min_overlap,
                    rebuild=rebuild,
                    output_dir=stage_dir,
                    db=db,
                    isolation_backend=isolation_backend,
                    retrieve_fn=retrieve_fn,
                    decompose_fn=decompose_fn,
                    research_fn=research_fn,
                    on_progress=_on_progress,
                    concurrency=stage_concurrency,
                    session_factory=AsyncSessionLocal if use_eval_concurrency else None,
                )
                if callable(getattr(db, "execute", None)):
                    await replace_stage_cases(
                        db,
                        run_id,
                        stage_key,
                        res.case_records,
                        query_map=query_map,
                    )
                stage_results.append(res)
                # 每完成一阶段即增量写入 summary_metrics，保障单阶段重跑与中途崩溃续跑完全脱离磁盘。
                merged_by_stage = {r.stage: stage_result_to_detail_dict(r) for r in stage_results}
                for p_key, p_entry in prior_details_by_stage.items():
                    if p_key not in merged_by_stage and p_key in stages:
                        merged_by_stage[p_key] = dict(p_entry)
                ordered_partial_details = [
                    merged_by_stage[s] for s in stages if s in merged_by_stage
                ]
                run_row.summary_metrics = {
                    "stages_detail": ordered_partial_details,
                    "small2big_delta": compute_small2big_delta(stage_results),
                }
                await async_commit_now(db)
                if res.operational.get("aborted"):
                    aborted_stage_res = res
                    break

            small2big_delta = compute_small2big_delta(stage_results)
            stages_detail = [stage_result_to_detail_dict(r) for r in stage_results]
            summary_metrics: dict[str, Any] = {
                "stages_detail": stages_detail,
                "small2big_delta": small2big_delta,
            }
            if aborted_stage_res is not None:
                ab_op = aborted_stage_res.operational
                summary_metrics["aborted"] = True
                summary_metrics["aborted_stage"] = aborted_stage_res.stage
                summary_metrics["aborted_reason"] = ab_op.get("aborted_reason")
                summary_metrics["fault_provider"] = ab_op.get("fault_provider")
                summary_metrics["fault_capability"] = ab_op.get("fault_capability")
                summary_metrics["upstream_code"] = ab_op.get("upstream_code")

            if aborted_stage_res is not None:
                run_row.status = EvalRunStatus.FAILED
                run_row.error = _format_eval_abort_error(
                    aborted_stage_res.operational, stage=aborted_stage_res.stage
                )
                run_row.summary_metrics = summary_metrics
                run_row.artifact_path = None
                run_row.finished_at = now()
                await async_commit_now(db)
                return {"status": EvalRunStatus.FAILED, "run_id": run_id, "error": run_row.error}

            run_row.status = EvalRunStatus.OK
            run_row.progress = {
                "done": total_steps,
                "total": total_steps,
                "current_stage": None,
            }
            run_row.summary_metrics = summary_metrics
            run_row.artifact_path = None
            run_row.finished_at = now()
            await async_commit_now(db)
            return {"status": EvalRunStatus.OK, "run_id": run_id}
        except Exception as exc:  # noqa: BLE001
            logger.exception("eval run failed", run_id=run_id)
            run_row.status = EvalRunStatus.FAILED
            run_row.error = f"{type(exc).__name__}: {exc}"[:1000]
            run_row.finished_at = now()
            await async_commit_now(db)
            return {"status": EvalRunStatus.FAILED, "run_id": run_id, "error": run_row.error}


class EvalRunInput(BaseModel):
    """Hatchet 阶梯评测与 Suite R 跑批任务入参契约。"""

    run_id: str
    resume: bool = False


@hatchet.task(
    name="run-eval",
    input_validator=EvalRunInput,
    retries=0,
    execution_timeout=timedelta(hours=4),
    schedule_timeout=timedelta(hours=24),
)
async def run_eval_task(input: EvalRunInput, ctx: Context) -> dict[str, Any]:
    """Hatchet 原生异步任务入口：在 Worker 事件循环中直接执行评测跑批（不自动重试）。"""

    from app.providers.llm import set_role_resolver
    from app.services import model_config_service, runtime_settings

    # Worker 进程不经过 FastAPI 中间件与 lifespan，加载控制台保存的运行时配置与模型角色解析器。
    await asyncio.to_thread(runtime_settings.ensure_runtime_overrides)
    set_role_resolver(model_config_service.role_endpoint)
    return await execute_eval_run(run_id=input.run_id, resume=input.resume)
