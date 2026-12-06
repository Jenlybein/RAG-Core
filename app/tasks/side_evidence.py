"""Hatchet 原生异步 RAGAS 语义评测任务（#109 / #296 / ADR-0012）。

所有跑批状态、进度、汇总、Markdown 报告与逐题明细直接持久化到 PostgreSQL
（``ragas_eval_runs`` 与 ``ragas_eval_cases``），不再向磁盘写 ``status.json`` /
``results.json`` / ``report.md``，彻底解耦 API 与 Worker 的共享磁盘卷。
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
from typing import Any

# 在 Worker 导入 ragas 前即禁用其内置遥测上报，防止同步 requests.post 阻塞事件循环。
os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")

from hatchet_sdk import Context
from pydantic import BaseModel
import structlog

from app.db.async_session import AsyncSessionLocal
from app.db.base import now
from app.db.transaction import async_commit_now
from app.hatchet_app import hatchet
from app.repositories.eval_case_repository import upsert_ragas_cases_batch, upsert_ragas_run
from app.services.eval_manifest import REPO_ROOT
from app.services.side_evidence import normalize_ragas_endpoints

logger = structlog.get_logger(__name__)

#: 默认 RAGAS 复杂语义评测题库，锚在仓库根。
RAGAS_COMPLEX_PATH = REPO_ROOT / "eval" / "ragas_complex.json"
ANSWERS_PATH = REPO_ROOT / "eval" / "answers_v1.json"


class SideEvidenceInput(BaseModel):
    """Hatchet RAGAS 语义评测跑批任务入参契约。"""

    run_id: str
    out_dir: str | None = None
    limit: int | None = None
    answers_path: str | None = None
    dataset_id: str = "ragas-complex-v1"
    query_variant: str = "rewrite"
    endpoints: list[str] | None = None
    tenant_id: str | None = None


async def _run_side_evidence(
    *,
    cases: list[dict[str, Any]],
    out_dir: Path | None = None,
    run_id: str,
    limit: int | None,
    tenant_id: str | None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    dataset_fingerprint: str | None = None,
    query_variant: str = "rewrite",
    endpoints: list[str] | None = None,
    on_progress: Any = None,
    on_complete: Any = None,
) -> dict[str, Any]:
    """在 Hatchet Worker 原生事件循环中跑一轮 RAGAS 语义评测。**不关共享客户端**——归 Worker lifespan。"""

    from app.services.side_evidence_run import run_once

    return await run_once(
        cases=cases,
        out_dir=out_dir,
        run_id=run_id,
        limit=limit,
        tenant_id=tenant_id,
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        dataset_fingerprint=dataset_fingerprint,
        query_variant=query_variant,
        endpoints=endpoints,
        on_progress=on_progress,
        on_complete=on_complete,
    )


async def _persist_ragas_run_state(run_id: str, **fields: Any) -> None:
    async with AsyncSessionLocal() as db:
        await upsert_ragas_run(db, run_id, **fields)
        await async_commit_now(db)


@hatchet.task(
    name="run-side-evidence",
    input_validator=SideEvidenceInput,
    retries=0,
    execution_timeout=timedelta(hours=2),
    schedule_timeout=timedelta(hours=24),
)
async def run_side_evidence_task(input: SideEvidenceInput, ctx: Context) -> dict[str, Any]:
    """Hatchet 原生异步任务入口：执行 RAGAS 语义评测并增量写入 PostgreSQL（不自动重试）。"""

    from app.providers.llm import set_role_resolver
    from app.services import model_config_service, runtime_settings

    # 确保 RAGAS 多接口（rewrite / decompose / research）在 Worker 进程内同样走数据库三层模型治理
    # 与运行期热配置（RERANK_ENABLED / QUERY_REWRITE_TIMEOUT_MS 等），绝不静默回落 .env 旧值。
    set_role_resolver(model_config_service.role_endpoint)
    await asyncio.to_thread(runtime_settings.ensure_runtime_overrides)

    ordered_endpoints = normalize_ragas_endpoints(
        endpoints=input.endpoints, query_variant=input.query_variant
    )
    dataset_id = input.dataset_id or "ragas-complex-v1"
    await _persist_ragas_run_state(
        input.run_id,
        status="running",
        clear_error=True,
        judge_model="unknown",
        tenant_id=input.tenant_id,
        dataset_id=dataset_id,
        query_variant=input.query_variant,
        endpoints=ordered_endpoints,
        started_at=now(),
    )

    try:
        from app.eval.dataset import compute_dataset_fingerprint

        dataset_version: str | None = None
        dataset_fingerprint: str | None = None
        cases: list[dict[str, Any]] = []

        if input.answers_path:
            answers_file = Path(input.answers_path)
            raw_answers = await asyncio.to_thread(answers_file.read_text, encoding="utf-8")
            payload = json.loads(raw_answers)
            cases = [case for case in payload.get("cases", []) if case.get("status") == "ok"]
        else:
            # 优先读取数据库中的 RAGAS 复杂题库（含管理员在线增删改的最新版本），回落仓库内置 JSON
            try:
                from app.models.eval_dataset import EvalDataset

                async with AsyncSessionLocal() as db:
                    ds_row = await db.get(EvalDataset, dataset_id)
                if ds_row is not None and isinstance(ds_row.payload_json, dict):
                    cases = [
                        dict(q)
                        for q in (ds_row.payload_json.get("questions") or [])
                        if isinstance(q, dict)
                    ]
                    dataset_version = ds_row.version
                    dataset_fingerprint = ds_row.dataset_fingerprint or compute_dataset_fingerprint(
                        ds_row.payload_json
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("ragas_dataset_db_read_failed", error=type(exc).__name__)

            if not cases:
                from app.eval.registry import get_builtin_dataset

                builtin_spec = get_builtin_dataset(dataset_id)
                fallback_path = (
                    builtin_spec.questions_path
                    if builtin_spec is not None and builtin_spec.questions_path.is_file()
                    else RAGAS_COMPLEX_PATH
                )
                if fallback_path.is_file():
                    raw_ragas = await asyncio.to_thread(fallback_path.read_text, encoding="utf-8")
                    payload = json.loads(raw_ragas)
                    cases = [
                        dict(q) for q in (payload.get("questions") or []) if isinstance(q, dict)
                    ]
                    dataset_version = str(payload.get("version") or "v1")
                    dataset_fingerprint = compute_dataset_fingerprint(payload)
            if not cases and ANSWERS_PATH.is_file():
                raw_answers = await asyncio.to_thread(ANSWERS_PATH.read_text, encoding="utf-8")
                payload = json.loads(raw_answers)
                cases = [case for case in payload.get("cases", []) if case.get("status") == "ok"]

        if not cases:
            await _persist_ragas_run_state(
                input.run_id,
                status="failed",
                error="没有可用的答案集或 RAGAS 评测题库：请检查 ragas-complex-v1 题库配置",
                finished_at=now(),
            )
            return {"status": "failed", "run_id": input.run_id}

        async def _on_progress(event: dict[str, Any]) -> None:
            completed = event.get("completed_case")
            async with AsyncSessionLocal() as db:
                if completed is not None:
                    ep_name, order_idx, case_dict = completed
                    await upsert_ragas_cases_batch(
                        db, input.run_id, str(ep_name), [(int(order_idx), case_dict)]
                    )
                await upsert_ragas_run(
                    db,
                    input.run_id,
                    status="running",
                    judge_model=event.get("judge_model"),
                    progress=event.get("progress"),
                    summary=event.get("summary"),
                    endpoints=event.get("endpoints"),
                    endpoints_summary=event.get("endpoints_summary"),
                    query_variant=event.get("query_variant"),
                    dataset_id=dataset_id,
                    dataset_version=dataset_version,
                    dataset_fingerprint=dataset_fingerprint,
                )
                await async_commit_now(db)

        async def _on_complete(event: dict[str, Any]) -> None:
            await _persist_ragas_run_state(
                input.run_id,
                status=str(event.get("status") or "ok"),
                error=event.get("error"),
                clear_error=event.get("error") is None,
                judge_model=event.get("judge_model"),
                progress=event.get("progress"),
                summary=event.get("summary"),
                endpoints=event.get("endpoints"),
                endpoints_summary=event.get("endpoints_summary"),
                query_variant=event.get("query_variant"),
                dataset_id=dataset_id,
                dataset_version=dataset_version,
                dataset_fingerprint=dataset_fingerprint,
                report_markdown=event.get("report_markdown"),
                finished_at=now(),
            )

        result = await _run_side_evidence(
            cases=cases,
            out_dir=None,
            run_id=input.run_id,
            limit=input.limit,
            tenant_id=input.tenant_id,
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            dataset_fingerprint=dataset_fingerprint,
            query_variant=input.query_variant or "rewrite",
            endpoints=input.endpoints,
            on_progress=_on_progress,
            on_complete=_on_complete,
        )
        logger.info(
            "side evidence finished",
            run_id=input.run_id,
            status=result["status"],
            scored=(result.get("summary") or {}).get("scored"),
        )
        return {"status": result["status"], "run_id": input.run_id}
    except Exception as exc:  # noqa: BLE001 - 任务失败要落成状态，而不是只在 Worker 日志里
        logger.exception("side evidence crashed", run_id=input.run_id)
        await _persist_ragas_run_state(
            input.run_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
            finished_at=now(),
        )
        return {"status": "failed", "run_id": input.run_id}
