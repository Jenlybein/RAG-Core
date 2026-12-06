"""双轨评测中心与题库版本指纹验收（#311）。

接缝：
1. 控制面 HTTP API（题库详情、单题增删改、版本指纹递增、历史 Run 失配标记）；
2. 对比引擎（``dataset_fingerprint`` 可比性校验 + 退步题优先明细）；
3. 离线四维 RAGAS 语义评测接缝（确定性 Fake 裁判 + 离线固定参考生成器，零外网调用）。
"""

from __future__ import annotations

import asyncio
import importlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import pytest
from fastapi.testclient import TestClient

from app.core import passwords
from app.eval.compare import compare_runs
from app.eval.dataset import compute_dataset_fingerprint
from app.models.account import Account
from app.models.eval_dataset import EvalDataset
from app.models.eval_run import EvalRun, EvalRunStatus, EvalRunType
from app.models.plan import PLAN_CODES, PLAN_PRESETS, Plan, plan_row_of
from app.services.side_evidence import (
    normalize_ragas_endpoints,
    run_multi_endpoint_side_evidence,
    run_side_evidence,
)
from tests.fake_db import MemoryPlanCache, RecordingSession, override_all_db

ADMIN_ID = "00000000-0000-4000-8000-000000000092"
ADMIN_PASSWORD = "admin-password"
WRITE_HEADERS = {"x-requested-with": "XMLHttpRequest"}
SEEDED_AT = datetime(2026, 2, 1, 8, 0, 0)


def _seed_eval_world() -> dict[type, list[Any]]:
    plans = []
    for idx, code in enumerate(PLAN_CODES, start=1):
        row = plan_row_of(PLAN_PRESETS[code])
        row.id = idx
        plans.append(row)
    admin = Account(
        id=ADMIN_ID,
        username="admin",
        password_hash=passwords.hash_password(ADMIN_PASSWORD),
        role="admin",
        tenant_id=None,
        status="active",
        created_at=SEEDED_AT,
        updated_at=SEEDED_AT,
    )
    payload = {
        "k": 5,
        "track": "standard",
        "questions": [
            {
                "id": "q-1",
                "type": "factual",
                "query": "部署指南中的健康检查端口是多少？",
                "slice": "overall",
                "relevant": [],
                "trap": [],
            },
            {
                "id": "q-2",
                "type": "policy",
                "query": "超额调用如何计费？",
                "slice": "table_target",
                "relevant": [],
                "trap": [],
            },
        ],
    }
    fp_v1 = compute_dataset_fingerprint(payload)
    ds = EvalDataset(
        id="ds-custom-v1",
        name="自定义标准题库",
        version="v1",
        track="standard",
        description="测试题库",
        k=5,
        question_count=2,
        corpus_hash="abcd1234",
        dataset_fingerprint=fp_v1,
        payload_json=payload,
        validation_stats={"ok": True},
        source="custom",
        created_by="admin",
        created_at=SEEDED_AT,
        updated_at=SEEDED_AT,
    )
    run_old = EvalRun(
        id="run-old-1",
        dataset_id="ds-custom-v1",
        run_type=EvalRunType.STAGE,
        stages=["stage0"],
        status=EvalRunStatus.OK,
        config_snapshot={"top_k": 5},
        comparability_key={
            "dataset_id": "ds-custom-v1",
            "dataset_version": "v1",
            "dataset_fingerprint": fp_v1,
            "corpus_hash": "abcd1234",
            "k": 5,
            "min_overlap": 0.3,
            "scoring_criterion": "span_overlap",
        },
        summary_metrics={
            "stages_detail": [{"stage": "stage0", "summary": {"k": 5, "ranking": {}}}]
        },
        created_by="admin",
        created_at=SEEDED_AT,
    )
    return {
        Plan: plans,
        Account: [admin],
        EvalDataset: [ds],
        EvalRun: [run_old],
    }


@pytest.fixture()
def eval_client():
    main = importlib.import_module("app.main")
    console_deps = importlib.import_module("app.api.console_deps")

    db = RecordingSession(rows=_seed_eval_world())
    plan_cache = MemoryPlanCache()
    override_all_db(main.app, db)
    main.app.dependency_overrides[console_deps.get_plan_cache] = lambda: plan_cache

    try:
        with TestClient(main.app) as client:
            resp = client.post(
                "/console/login",
                json={"username": "admin", "password": ADMIN_PASSWORD},
            )
            assert resp.status_code == 200, resp.text
            yield client, db
    finally:
        main.app.dependency_overrides.clear()


def test_dataset_question_crud_bumps_fingerprint_and_marks_old_runs_outdated(eval_client) -> None:
    client, _ = eval_client

    # 1. 初始状态：历史 Run 与题库版本匹配，未过时
    runs_before = client.get("/console/eval/runs").json()["data"]["items"]
    assert runs_before[0]["id"] == "run-old-1"
    assert runs_before[0]["dataset_outdated"] is False

    detail_v1 = client.get("/console/eval/datasets/ds-custom-v1").json()["data"]
    fp_v1 = detail_v1["dataset_fingerprint"]
    assert detail_v1["version"] == "v1"
    assert len(detail_v1["questions"]) == 2
    assert detail_v1["outdated_run_count"] == 0

    # 2. 新增一道题 → 版本升为 v2、指纹变化、历史 Run 标为 dataset_outdated=True
    added = client.post(
        "/console/eval/datasets/ds-custom-v1/questions",
        headers=WRITE_HEADERS,
        json={
            "id": "q-3",
            "query": "如何回滚文档版本？",
            "type": "factual",
            "slice": "rewrite_target",
        },
    )
    assert added.status_code == 200
    ds_v2 = added.json()["data"]["dataset"]
    assert ds_v2["version"] == "v2"
    assert ds_v2["question_count"] == 3
    assert ds_v2["dataset_fingerprint"] != fp_v1
    assert added.json()["data"]["affected_runs"] == 1

    runs_after = client.get("/console/eval/runs").json()["data"]["items"]
    assert runs_after[0]["dataset_outdated"] is True
    assert runs_after[0]["latest_dataset_version"] == "v2"
    assert runs_after[0]["latest_dataset_fingerprint"] == ds_v2["dataset_fingerprint"]

    # 3. 编辑该题 → 版本升为 v3、指纹再次变化
    patched = client.patch(
        "/console/eval/datasets/ds-custom-v1/questions/q-3",
        headers=WRITE_HEADERS,
        json={"query": "如何在保留历史稿的前提下回滚文档版本？"},
    )
    assert patched.status_code == 200
    ds_v3 = patched.json()["data"]["dataset"]
    assert ds_v3["version"] == "v3"
    assert ds_v3["dataset_fingerprint"] != ds_v2["dataset_fingerprint"]

    # 4. 删除该题 → 版本升为 v4、题数回到 2
    deleted = client.delete(
        "/console/eval/datasets/ds-custom-v1/questions/q-3",
        headers=WRITE_HEADERS,
    )
    assert deleted.status_code == 200
    ds_v4 = deleted.json()["data"]["dataset"]
    assert ds_v4["version"] == "v4"
    assert ds_v4["question_count"] == 2


def test_compare_blocks_fingerprint_mismatch_and_splits_regressions_first() -> None:
    base_run = {
        "id": "r-base",
        "dataset_id": "golden-v1",
        "status": "ok",
        "comparability_key": {
            "dataset_id": "golden-v1",
            "dataset_version": "v1",
            "dataset_fingerprint": "aaaa1111bbbb2222",
            "corpus_hash": "h1",
            "k": 5,
            "min_overlap": 0.3,
            "scoring_criterion": "span_overlap",
        },
        "summary_metrics": {
            "stages_detail": [
                {
                    "stage": "stage0",
                    "summary": {
                        "k": 5,
                        "ranking": {"hit_at_5": 0.8, "full_hit_at_5": 0.6, "mrr": 0.7},
                    },
                    "cases": [
                        {
                            "id": "q1",
                            "query": "A",
                            "type": "factual",
                            "hit_at_k": 1.0,
                            "full_hit_at_k": 1.0,
                            "reciprocal_rank": 1.0,
                        },
                        {
                            "id": "q2",
                            "query": "B",
                            "type": "factual",
                            "hit_at_k": 0.0,
                            "full_hit_at_k": 0.0,
                            "reciprocal_rank": 0.0,
                        },
                    ],
                }
            ]
        },
    }
    mismatch_target = {
        **base_run,
        "id": "r-mismatch",
        "comparability_key": {
            **base_run["comparability_key"],
            "dataset_fingerprint": "cccc3333dddd4444",
        },
    }
    res_bad = compare_runs(base_run, mismatch_target)
    assert res_bad.comparable is False
    assert any("dataset_fingerprint" in reason for reason in res_bad.reasons)

    same_fp_target = {
        **base_run,
        "id": "r-target",
        "summary_metrics": {
            "stages_detail": [
                {
                    "stage": "stage0",
                    "summary": {
                        "k": 5,
                        "ranking": {"hit_at_5": 0.8, "full_hit_at_5": 0.6, "mrr": 0.7},
                    },
                    "cases": [
                        {
                            "id": "q1",
                            "query": "A",
                            "type": "factual",
                            "hit_at_k": 0.0,
                            "full_hit_at_k": 0.0,
                            "reciprocal_rank": 0.0,
                        },
                        {
                            "id": "q2",
                            "query": "B",
                            "type": "factual",
                            "hit_at_k": 1.0,
                            "full_hit_at_k": 1.0,
                            "reciprocal_rank": 0.5,
                        },
                    ],
                }
            ]
        },
    }
    res_ok = compare_runs(base_run, same_fp_target)
    assert res_ok.comparable is True
    assert [r["id"] for r in res_ok.regressions] == ["q1"]
    assert [r["id"] for r in res_ok.improvements] == ["q2"]


class _FakeFourMetricJudge:
    model = "fake-ragas-judge-v1"

    async def generate_reference_answer(self, question: str, contexts: Sequence[str]) -> str:
        return f"基于上下文回答：{contexts[0]}" if contexts else ""

    async def context_precision(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> float | None:
        if "FAIL" in question:
            raise RuntimeError("429 TooManyRequests")
        return 0.9

    async def context_recall(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> float | None:
        return 0.8

    async def faithfulness(
        self, *, question: str, contexts: Sequence[str], response: str
    ) -> float | None:
        return 0.95

    async def answer_relevancy(self, *, question: str, response: str) -> float | None:
        return 0.85


def test_full_four_metric_ragas_pipeline_excludes_errors_from_average(tmp_path: Path) -> None:
    cases = [
        {"id": "r1", "type": "multi_hop", "query": "正常复杂题", "reference": "标准答案1"},
        {"id": "r2", "type": "multi_hop", "query": "FAIL 限流题", "reference": "标准答案2"},
    ]

    async def _fake_retrieve(q: str) -> Sequence[str]:
        return [f"召回片段：{q}"]

    result = asyncio.run(
        run_side_evidence(
            cases=cases,
            judge=_FakeFourMetricJudge(),
            retrieve=_fake_retrieve,
            out_dir=tmp_path,
            run_id="20261205T080000Z",
            dataset_id="ragas-complex-v1",
            dataset_version="v1",
            dataset_fingerprint="deadbeef12345678",
        )
    )
    assert result["status"] == "partial"
    summary = result["summary"]
    assert summary["scored"] == 1
    assert summary["unscored"] == 1
    assert summary["context_precision"] == 0.9
    assert summary["context_recall"] == 0.8
    assert summary["faithfulness"] == 0.95
    assert summary["answer_relevancy"] == 0.85

    saved_results = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert saved_results["dataset_id"] == "ragas-complex-v1"
    assert saved_results["dataset_fingerprint"] == "deadbeef12345678"
    assert saved_results["cases"][0]["response"].startswith("基于上下文回答：")
    assert saved_results["cases"][1]["error"] is not None


def test_multi_endpoint_ragas_pipeline_writes_comparison_and_preserves_back_compat(
    tmp_path: Path,
) -> None:
    assert normalize_ragas_endpoints(["research", "direct", "rewrite"]) == [
        "retrieve",
        "rewrite",
        "research",
    ]
    assert normalize_ragas_endpoints(None, "direct") == ["retrieve"]
    assert normalize_ragas_endpoints(None, "rewrite") == ["rewrite"]

    cases = [
        {"id": "r1", "type": "multi_hop", "query": "复杂多跳题", "reference": "标准答案1"},
        {"id": "r2", "type": "comparison", "query": "对比题", "reference": "标准答案2"},
    ]

    async def _make_retriever(ep: str):
        async def _fn(q: str) -> Sequence[str]:
            return [f"[{ep}] 片段：{q}"]

        return _fn

    async def _run() -> dict:
        retrievers = {
            ep: await _make_retriever(ep) for ep in ("retrieve", "rewrite", "decompose", "research")
        }
        return await run_multi_endpoint_side_evidence(
            cases=cases,
            judge=_FakeFourMetricJudge(),
            retrievers=retrievers,
            endpoints=["research", "retrieve", "rewrite", "decompose"],
            out_dir=tmp_path,
            run_id="20261205T110000Z",
            dataset_id="ragas-complex-v1",
            dataset_version="v1",
            dataset_fingerprint="abcd1234efgh5678",
        )

    result = asyncio.run(_run())
    assert result["status"] == "ok"
    assert result["endpoints"] == ["retrieve", "rewrite", "decompose", "research"]
    assert len(result["endpoints_detail"]) == 4

    saved_results = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert saved_results["endpoints"] == ["retrieve", "rewrite", "decompose", "research"]
    assert [e["endpoint"] for e in saved_results["endpoints_detail"]] == [
        "retrieve",
        "rewrite",
        "decompose",
        "research",
    ]
    assert saved_results["summary"]["scored"] == 2
    assert saved_results["cases"][0]["response"].startswith("基于上下文回答：[research]")

    report_md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "## 多接口横向对比" in report_md
    assert "普通检索 (/rag/retrieve)" in report_md
    assert "深度研究 (/rag/research)" in report_md


def test_ragas_retrieval_error_preserves_upstream_diagnostics_and_stage_cases_loader(
    tmp_path: Path,
) -> None:
    from app.core.exceptions import AppError, ErrorCode
    from app.repositories.eval_case_repository import build_eval_case_row_values

    async def _failing_retrieve(_q: str) -> Sequence[str]:
        raise AppError(
            ErrorCode.MODEL_CALL_FAILED,
            "model call failed",
            data={
                "upstream": {
                    "provider": "ark",
                    "status_code": 403,
                    "upstream_code": "AccountOverdueError",
                }
            },
        )

    result = asyncio.run(
        run_multi_endpoint_side_evidence(
            cases=[{"id": "r1", "type": "multi_hop", "query": "测试题", "reference": "标准答案"}],
            judge=_FakeFourMetricJudge(),
            retrievers={"decompose": _failing_retrieve},
            endpoints=["decompose"],
            out_dir=tmp_path / "ragas",
            run_id="20261205T111000Z",
        )
    )
    assert result["status"] == "failed"
    err = result["endpoints_detail"][0]["cases"][0]["error"]
    assert err.startswith("[retrieval] ")
    assert "AccountOverdueError" in err
    assert "status_code=403" in err

    # 标准阶梯评测行规范化并剥离 excerpt（ADR-0012）
    row = build_eval_case_row_values(
        "std_run",
        "stage0",
        {
            "id": "q01",
            "hit_at_k": 1.0,
            "reciprocal_rank": 1.0,
            "returned": [{"document": "doc_a", "start": 0, "end": 5, "excerpt": "secret"}],
        },
        case_order=0,
    )
    assert row is not None
    assert row["case_id"] == "q01"
    assert "excerpt" not in row["detail_json"]["returned"][0]


def test_research_direct_fast_path_passes_raw_and_rewritten_queries() -> None:
    from app.services.research.graph import run_research
    from app.services.research.state import PlannedQuery, ResearchPlan

    captured: list[tuple[str, str | None]] = []

    class _FakeLLM:
        async def chat_structured(self, schema, *, system: str, user: str):
            if schema is ResearchPlan:
                return ResearchPlan(
                    intent="search",
                    route="direct",
                    points=["查询限流错误码"],
                    queries=[PlannedQuery(point=1, query="接口限流错误码排查")],
                    rewritten_query="接口限流错误码排查",
                )
            return schema(answer="按文档 [1] 处理", citations=[1], uncovered_points=[])

    async def _llm_factory():
        return _FakeLLM()

    async def _unused_search(_q: str):
        raise AssertionError("direct_search should handle direct fast path")

    async def _direct_search(raw_q: str, rewritten_q: str | None):
        captured.append((raw_q, rewritten_q))
        return [
            {
                "chunk_id": "c1",
                "document_id": "d1",
                "kb_id": "k1",
                "title": "T",
                "content": "错误码 E2048 表示限流",
            }
        ]

    outcome = asyncio.run(
        run_research(
            query="接口老是 429 被限流怎么查？",
            tenant_id="t1",
            search=_unused_search,
            direct_search=_direct_search,
            llm_factory=_llm_factory,
        )
    )
    assert captured == [("接口老是 429 被限流怎么查？", "接口限流错误码排查")]
    assert outcome.searches == 1
    assert len(outcome.materials) == 1
