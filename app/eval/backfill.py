"""历史磁盘评测产物一次性幂等回填 PostgreSQL 工具（ADR-0012）。

入口：``python -m app.eval backfill-db``。
- 扫描 ``eval/runs/subsystem/<run_id>/stage*/results.json`` → 写入 ``eval_run_cases``
  （仅回填不存语料正文，若 ``eval_runs`` 中已存在记录则复用，缺失且带 ``ladder_summary.json``
  或阶段汇总时亦可补齐 ``eval_runs`` 行）。
- 扫描 ``eval/runs/side-evidence/<run_id>/{status.json,results.json,report.md}`` →
  写入 ``ragas_eval_runs`` 与 ``ragas_eval_cases``。
- 重复执行完全幂等，并逐批校验磁盘条数与入库行数是否一致。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now
from app.eval.registry import get_builtin_dataset
from app.models.eval_dataset import EvalDataset
from app.models.eval_run import EvalRun
from app.models.eval_run_case import EvalRunCase
from app.models.ragas_eval import RagasEvalCase
from app.repositories.eval_case_repository import (
    compact_endpoints_summary,
    replace_ragas_endpoint_cases,
    replace_stage_cases,
    upsert_ragas_run,
)
from app.services.eval_manifest import REPO_ROOT
from app.services.side_evidence import normalize_ragas_endpoints

DEFAULT_SUBSYSTEM_RUNS_DIR = REPO_ROOT / "eval" / "runs" / "subsystem"
DEFAULT_RAGAS_RUNS_DIR = REPO_ROOT / "eval" / "runs" / "side-evidence"
_RUN_TS_RE = re.compile(r"^(\d{8}T\d{6}Z)")


@dataclass
class BackfillReport:
    standard_runs: int = 0
    standard_stages: int = 0
    standard_cases_disk: int = 0
    standard_cases_db: int = 0
    standard_skipped_orphan: list[str] = field(default_factory=list)
    ragas_runs: int = 0
    ragas_endpoints: int = 0
    ragas_cases_disk: int = 0
    ragas_cases_db: int = 0
    mismatches: list[str] = field(default_factory=list)


def _parse_run_timestamp(run_id: str) -> datetime | None:
    match = _RUN_TS_RE.match(run_id)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).replace(
            tzinfo=None
        )
    except ValueError:
        return None


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def _load_query_map(
    db: AsyncSession, dataset_id: str | None, cache: dict[str, dict[str, str]]
) -> dict[str, str]:
    if not dataset_id:
        return {}
    if dataset_id in cache:
        return cache[dataset_id]
    qmap: dict[str, str] = {}
    raw_questions: list[dict[str, Any]] = []
    ds_row = await db.get(EvalDataset, dataset_id)
    if ds_row is not None and isinstance(ds_row.payload_json, dict):
        raw_questions = [
            q for q in (ds_row.payload_json.get("questions") or []) if isinstance(q, dict)
        ]
    if not raw_questions:
        spec = get_builtin_dataset(dataset_id)
        if spec is not None and spec.questions_path.is_file():
            raw = _read_json_dict(spec.questions_path)
            raw_questions = [q for q in (raw.get("questions") or []) if isinstance(q, dict)]
    for q in raw_questions:
        qid = str(q.get("id") or "").strip()
        if qid:
            qmap[qid] = str(q.get("query") or q.get("question") or "")
    cache[dataset_id] = qmap
    return qmap


async def backfill_eval_runs_to_db(
    db: AsyncSession,
    *,
    subsystem_dir: Path = DEFAULT_SUBSYSTEM_RUNS_DIR,
    ragas_dir: Path = DEFAULT_RAGAS_RUNS_DIR,
    dry_run: bool = False,
    include_orphan_standard: bool = False,
) -> BackfillReport:
    """将磁盘历史标准阶梯评测与 RAGAS 语义评测产物幂等导入 PostgreSQL。"""

    report = BackfillReport()
    query_map_cache: dict[str, dict[str, str]] = {}

    if subsystem_dir.is_dir():
        for run_dir in sorted(p for p in subsystem_dir.iterdir() if p.is_dir()):
            run_id = run_dir.name
            stage_dirs = sorted(
                p for p in run_dir.iterdir() if p.is_dir() and (p / "results.json").is_file()
            )
            if not stage_dirs:
                continue
            run_row = await db.get(EvalRun, run_id)
            if run_row is None and not include_orphan_standard:
                report.standard_skipped_orphan.append(run_id)
                continue

            dataset_id = run_row.dataset_id if run_row is not None else None
            if dataset_id is None:
                first_payload = _read_json_dict(stage_dirs[0] / "results.json")
                dataset_id = str(first_payload.get("dataset_id") or "") or None
            qmap = await _load_query_map(db, dataset_id, query_map_cache)

            if run_row is None and include_orphan_standard and not dry_run:
                ladder_summary = _read_json_dict(run_dir / "ladder_summary.json")
                db.add(
                    EvalRun(
                        id=run_id,
                        dataset_id=dataset_id or "unknown",
                        run_type="ladder" if len(stage_dirs) > 1 else "stage",
                        stages=[p.name for p in stage_dirs],
                        status="ok",
                        config_snapshot={},
                        comparability_key={},
                        summary_metrics=ladder_summary or None,
                        created_at=_parse_run_timestamp(run_id) or now(),
                    )
                )
                await db.flush()

            report.standard_runs += 1
            for st_dir in stage_dirs:
                stage_name = st_dir.name
                payload = _read_json_dict(st_dir / "results.json")
                raw_cases = [c for c in (payload.get("cases") or []) if isinstance(c, dict)]
                unique_ids = {
                    str(c.get("id") or c.get("case_id") or "").strip()
                    for c in raw_cases
                    if str(c.get("id") or c.get("case_id") or "").strip()
                }
                report.standard_stages += 1
                report.standard_cases_disk += len(unique_ids)
                if not dry_run:
                    inserted = await replace_stage_cases(
                        db, run_id, stage_name, raw_cases, query_map=qmap
                    )
                    db_cnt = int(
                        (
                            await db.execute(
                                select(func.count())
                                .select_from(EvalRunCase)
                                .where(
                                    EvalRunCase.run_id == run_id,
                                    EvalRunCase.stage == stage_name,
                                )
                            )
                        ).scalar()
                        or 0
                    )
                    report.standard_cases_db += db_cnt
                    if inserted != len(unique_ids) or db_cnt != len(unique_ids):
                        report.mismatches.append(
                            f"standard:{run_id}/{stage_name} disk={len(unique_ids)} db={db_cnt}"
                        )

    if ragas_dir.is_dir():
        for run_dir in sorted(p for p in ragas_dir.iterdir() if p.is_dir()):
            run_id = run_dir.name
            status_doc = _read_json_dict(run_dir / "status.json")
            results_doc = _read_json_dict(run_dir / "results.json")
            report_path = run_dir / "report.md"
            if not status_doc and not results_doc and not report_path.is_file():
                continue

            raw_eps = status_doc.get("endpoints") or results_doc.get("endpoints")
            qv = status_doc.get("query_variant") or results_doc.get("query_variant")
            endpoints = normalize_ragas_endpoints(
                endpoints=raw_eps if isinstance(raw_eps, list) else None,
                query_variant=str(qv) if qv is not None else None,
            )
            raw_detail = results_doc.get("endpoints_detail")
            top_cases = [c for c in (results_doc.get("cases") or []) if isinstance(c, dict)]
            ep_entries: list[dict[str, Any]] = []
            if isinstance(raw_detail, list) and raw_detail:
                ep_entries = [e for e in raw_detail if isinstance(e, dict) and e.get("endpoint")]
            elif top_cases or isinstance(results_doc.get("summary"), dict):
                ep_entries = [
                    {
                        "endpoint": endpoints[0],
                        "summary": results_doc.get("summary") or {},
                        "cases": top_cases,
                    }
                ]

            report_md: str | None = None
            if report_path.is_file():
                try:
                    report_md = report_path.read_text(encoding="utf-8")
                except OSError:
                    report_md = None

            report.ragas_runs += 1
            if not dry_run:
                ts = _parse_run_timestamp(run_id)
                cur_status = str(status_doc.get("status") or ("ok" if results_doc else "failed"))
                await upsert_ragas_run(
                    db,
                    run_id,
                    status=cur_status,
                    judge_model=(
                        str(status_doc.get("judge_model") or results_doc.get("judge_model"))
                        if (status_doc.get("judge_model") or results_doc.get("judge_model"))
                        else None
                    ),
                    error=str(status_doc["error"]) if status_doc.get("error") else None,
                    clear_error=not bool(status_doc.get("error")),
                    tenant_id=(
                        str(status_doc.get("tenant_id")) if status_doc.get("tenant_id") else None
                    ),
                    dataset_id=(
                        str(status_doc.get("dataset_id") or results_doc.get("dataset_id"))
                        if (status_doc.get("dataset_id") or results_doc.get("dataset_id"))
                        else None
                    ),
                    dataset_version=(
                        str(
                            status_doc.get("dataset_version")
                            or results_doc.get("dataset_version")
                        )
                        if (
                            status_doc.get("dataset_version")
                            or results_doc.get("dataset_version")
                        )
                        else None
                    ),
                    dataset_fingerprint=(
                        str(
                            status_doc.get("dataset_fingerprint")
                            or results_doc.get("dataset_fingerprint")
                        )
                        if (
                            status_doc.get("dataset_fingerprint")
                            or results_doc.get("dataset_fingerprint")
                        )
                        else None
                    ),
                    query_variant=str(qv) if qv is not None else None,
                    endpoints=endpoints,
                    progress=(
                        status_doc.get("progress")
                        if isinstance(status_doc.get("progress"), dict)
                        else None
                    ),
                    summary=(
                        results_doc.get("summary")
                        if isinstance(results_doc.get("summary"), dict)
                        else None
                    ),
                    endpoints_summary=compact_endpoints_summary(ep_entries),
                    report_markdown=report_md,
                    created_at=ts,
                    finished_at=ts if cur_status in ("ok", "failed", "error") else None,
                )

            for entry in ep_entries:
                ep_name = str(entry.get("endpoint") or "").strip()
                if not ep_name:
                    continue
                ep_cases = [c for c in (entry.get("cases") or []) if isinstance(c, dict)]
                unique_ids = {
                    str(c.get("id") or c.get("case_id") or "").strip()
                    for c in ep_cases
                    if str(c.get("id") or c.get("case_id") or "").strip()
                }
                report.ragas_endpoints += 1
                report.ragas_cases_disk += len(unique_ids)
                if not dry_run:
                    inserted = await replace_ragas_endpoint_cases(db, run_id, ep_name, ep_cases)
                    db_cnt = int(
                        (
                            await db.execute(
                                select(func.count())
                                .select_from(RagasEvalCase)
                                .where(
                                    RagasEvalCase.run_id == run_id,
                                    RagasEvalCase.endpoint == ep_name,
                                )
                            )
                        ).scalar()
                        or 0
                    )
                    report.ragas_cases_db += db_cnt
                    if inserted != len(unique_ids) or db_cnt != len(unique_ids):
                        report.mismatches.append(
                            f"ragas:{run_id}/{ep_name} disk={len(unique_ids)} db={db_cnt}"
                        )

    return report
