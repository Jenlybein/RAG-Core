"""Hatchet 原生异步旁证任务（#109 / #296）：Worker 里跑一遍 50 题语义旁证。

为什么放在 Worker 而不是请求线程里：一次 50 题，每题要跑检索 + 两个 ragas 指标，而 ragas
的 ContextPrecision / ContextRecall **不是每题一次调用**——它把每个片段拆成陈述句逐句
判相关性，实测粗算每题 20~30 次请求、单次 1.5 秒。50 题串行就是半小时量级（CPU 全程
不到 1%），所以跑批是异步的并且并发几题（``SIDE_EVIDENCE_CONCURRENCY``）。

任务**先写 ``running`` 状态再开跑**：控制台轮询靠这个文件区分「排队中」与「在跑」，
而不是靠「文件还没出现」去猜。跑的过程中每完成一题就原子更新一次 ``progress``，
界面因此能画进度条；跑完（无论成败）都会再写一次终态，所以状态文件永远是最后落地的
那个事实——请求成功不等于跑批成功。

本任务以 Hatchet 原生 ``async def`` 协程直接运行在单一 Worker 事件循环中，不创建临时
事件循环，也绝不在任务体内关闭进程级共享 HTTP 客户端（其释放由 ``app.hatchet_app.worker_lifespan``
在 Worker 优雅停机阶段统一收口）。
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

# 在 Worker 导入 ragas 前即禁用其内置遥测上报，防止同步 requests.post 阻塞事件循环。
os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")

import structlog
from hatchet_sdk import Context
from pydantic import BaseModel

from app.hatchet_app import hatchet
from app.services.eval_manifest import REPO_ROOT

logger = structlog.get_logger(__name__)

#: 默认 RAGAS 复杂语义评测题库，锚在仓库根。
RAGAS_COMPLEX_PATH = REPO_ROOT / "eval" / "ragas_complex.json"
ANSWERS_PATH = REPO_ROOT / "eval" / "answers_v1.json"


class SideEvidenceInput(BaseModel):
    """Hatchet RAGAS 语义评测跑批任务入参契约。"""

    run_id: str
    out_dir: str
    limit: int | None = None
    answers_path: str | None = None
    dataset_id: str = "ragas-complex-v1"
    query_variant: str = "rewrite"
    endpoints: list[str] | None = None
    tenant_id: str | None = None


async def _run_side_evidence(
    *,
    cases: list[dict[str, Any]],
    out_dir: Path,
    run_id: str,
    limit: int | None,
    tenant_id: str | None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    dataset_fingerprint: str | None = None,
    query_variant: str = "rewrite",
    endpoints: list[str] | None = None,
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
    )


@hatchet.task(
    name="run-side-evidence",
    input_validator=SideEvidenceInput,
    retries=0,
    execution_timeout=timedelta(hours=2),
    schedule_timeout=timedelta(hours=24),
)
async def run_side_evidence_task(input: SideEvidenceInput, ctx: Context) -> dict[str, Any]:
    """Hatchet 原生异步任务入口：执行语义旁证跑批并原子落盘状态与结果（不自动重试）。"""

    from app.providers.llm import set_role_resolver
    from app.services import model_config_service, runtime_settings
    from app.services.side_evidence import write_run, write_status

    # 确保 RAGAS 多接口（rewrite / decompose / research）在 Worker 进程内同样走数据库三层模型治理
    # 与运行期热配置（RERANK_ENABLED / QUERY_REWRITE_TIMEOUT_MS 等），绝不静默回落 .env 旧值。
    set_role_resolver(model_config_service.role_endpoint)
    await asyncio.to_thread(runtime_settings.ensure_runtime_overrides)

    target = Path(input.out_dir)
    await asyncio.to_thread(target.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(
        write_status,
        out_dir=target,
        run_id=input.run_id,
        status="running",
        error=None,
        judge_model="unknown",
        tenant_id=input.tenant_id,
        dataset_id=input.dataset_id or "ragas-complex-v1",
        query_variant=input.query_variant,
        endpoints=input.endpoints,
    )

    try:
        from app.eval.dataset import compute_dataset_fingerprint

        dataset_id = input.dataset_id or "ragas-complex-v1"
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
                from app.db.async_session import AsyncSessionLocal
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
            await asyncio.to_thread(
                write_run,
                out_dir=target,
                run_id=input.run_id,
                judge_model="unknown",
                summary={},
                results=[],
                status="failed",
                error="没有可用的答案集或 RAGAS 评测题库：请检查 ragas-complex-v1 题库配置",
                tenant_id=input.tenant_id,
            )
            return {"status": "failed", "run_id": input.run_id}

        result = await _run_side_evidence(
            cases=cases,
            out_dir=target,
            run_id=input.run_id,
            limit=input.limit,
            tenant_id=input.tenant_id,
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            dataset_fingerprint=dataset_fingerprint,
            query_variant=input.query_variant or "rewrite",
            endpoints=input.endpoints,
        )
        logger.info(
            "side evidence finished",
            run_id=input.run_id,
            status=result["status"],
            scored=result["summary"].get("scored"),
        )
        return {"status": result["status"], "run_id": input.run_id}
    except Exception as exc:  # noqa: BLE001 - 任务失败要落成状态，而不是只在 Worker 日志里
        logger.exception("side evidence crashed", run_id=input.run_id)
        await asyncio.to_thread(
            write_run,
            out_dir=target,
            run_id=input.run_id,
            judge_model="unknown",
            summary={},
            results=[],
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
            tenant_id=input.tenant_id,
        )
        return {"status": "failed", "run_id": input.run_id}
