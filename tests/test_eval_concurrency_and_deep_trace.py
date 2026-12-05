"""评测并发、多跳轨迹落盘、RAGAS 裁判理由与 ResearchCitation 序列化回归测试。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from app.eval.dataset import EvalDataset, EvalQuestion
from app.eval.isolation import EvalIsolationBackend, eval_document_id
from app.eval.runner import run_stage
from app.eval.scoring import AnswerUnit
from app.schemas.research import ResearchCitation
from app.services.side_evidence import (
    CaseResult,
    RetrievalBundle,
    run_multi_endpoint_side_evidence,
    write_run,
)


class _DummyIsolationBackend(EvalIsolationBackend):
    async def get_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any] | None:
        return {
            "id": kb_id,
            "tenant_id": tenant_id,
            "split_strategy": "structure",
            "settings": {"chunk_size": 512},
            "name": "eval",
            "description": "",
        }

    async def ensure_kb(self, **kwargs: Any) -> None:
        return None

    async def list_ready_doc_ids(self, tenant_id: str, kb_id: str) -> set[str]:
        return {eval_document_id("test-conc", "structure", "doc_a")}

    async def upsert_queued_document(self, **kwargs: Any) -> None:
        return None

    async def index_document(self, **kwargs: Any) -> int:
        return 1

    async def index_exists(self, index_name: str) -> bool:
        return True

    async def delete_index(self, index_name: str) -> None:
        return None

    async def delete_scope_data(self, tenant_id: str, kb_id: str) -> dict[str, int]:
        return {}


@pytest.mark.asyncio
async def test_run_stage_concurrent_preserves_order_and_parallelizes() -> None:
    """开启 concurrency > 1 时，并发执行且按原始题序产出结果，不乱序。"""

    corpus = {"doc_a": "Alpha section content for testing retrieval concurrency."}
    questions = tuple(
        EvalQuestion(
            id=f"q{i}",
            type="factual",
            query=f"question {i}",
            relevant=(AnswerUnit(document="doc_a", start=0, end=20),),
        )
        for i in range(6)
    )
    dataset = EvalDataset(k=5, questions=questions, corpus_hash="abc")

    active = 0
    max_active = 0

    async def fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        # 故意让靠前的题稍慢，验证输出顺序仍严格保序
        idx = int(str(kwargs["query"]).split()[-1])
        await asyncio.sleep(0.04 if idx % 2 == 0 else 0.01)
        active -= 1
        return {
            "retrieved_chunks": [
                {
                    "chunk_id": f"ck-{idx}",
                    "document_id": eval_document_id("test-conc", "structure", "doc_a"),
                    "content": corpus["doc_a"][:25],
                    "start": 0,
                    "end": 25,
                }
            ],
            "metadata": {"retrieval": {"degraded": False}},
        }

    res = await run_stage(
        "stage1",
        dataset,
        corpus,
        dataset_id="test-conc",
        isolation_backend=_DummyIsolationBackend(),
        retrieve_fn=fake_retrieve,
        concurrency=3,
    )
    assert max_active >= 2
    assert [c.id for c in res.case_scores] == [f"q{i}" for i in range(6)]
    assert res.summary.hit_at_1 == 1.0


@pytest.mark.asyncio
async def test_side_evidence_captures_judge_details_and_serializes_research_citation(
    tmp_path: Path,
) -> None:
    """RAGAS 旁证同时捕获四维裁判理由、开启两波并行，且能无损序列化 Pydantic ResearchCitation。"""

    class _DetailedJudge:
        model = "fake-detailed-judge"

        async def context_precision_detailed(
            self, *, question: str, contexts: list[str], reference: str
        ) -> tuple[float, list[dict[str, Any]]]:
            return 1.0, [{"rank": 1, "verdict": 1, "reason": "直接覆盖关键退款时效"}]

        async def context_recall_detailed(
            self, *, question: str, contexts: list[str], reference: str
        ) -> tuple[float, list[dict[str, Any]]]:
            return 1.0, [{"statement": "7 天内可退款", "attributed": 1, "reason": "切片明确写出"}]

        async def generate_reference_answer(self, question: str, contexts: list[str]) -> str:
            return "购买后 7 天内可原路退款。"

        async def faithfulness_detailed(
            self, *, question: str, contexts: list[str], response: str
        ) -> tuple[float, list[dict[str, Any]]]:
            return 1.0, [{"statement": "7 天内可原路退款", "verdict": 1, "reason": "有原文支撑"}]

        async def answer_relevancy_detailed(
            self, *, question: str, response: str
        ) -> tuple[float, dict[str, Any]]:
            return 0.92, {
                "all_noncommittal": False,
                "generated_questions": [
                    {"question": "多久内可以退款？", "noncommittal": False, "similarity": 0.92}
                ],
            }

        async def context_precision(self, **kwargs: Any) -> float:
            return 1.0

        async def context_recall(self, **kwargs: Any) -> float:
            return 1.0

    async def fake_research_retriever(_q: str) -> RetrievalBundle:
        # 故意放一个未 dump 的 Pydantic ResearchCitation，验证 write_run 绝不抛 TypeError
        return RetrievalBundle(
            contexts=["购买后 7 天内可原路退款。"],
            trace={
                "endpoint": "research",
                "route": "multihop",
                "citations": [
                    ResearchCitation(text="7天内可退", evidence_ids=["E1"], status="supported")
                ],
            },
            chunks=[{"rank": 1, "chunk_id": "ck-1", "document": "refund_doc", "char_len": 12}],
        )

    out_dir = tmp_path / "run-1"
    result = await run_multi_endpoint_side_evidence(
        cases=[
            {"id": "ragas-1", "type": "multi_hop", "question": "怎么退款", "reference": "7天内可退"}
        ],
        judge=_DetailedJudge(),  # type: ignore[arg-type]
        retrievers={"research": fake_research_retriever},
        endpoints=["research"],
        out_dir=out_dir,
        run_id="20261205T140000Z",
        concurrency=2,
        metrics_parallel=True,
    )

    assert result["status"] == "ok"
    saved = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    case = saved["endpoints_detail"][0]["cases"][0]
    assert case["judge_details"]["context_precision"][0]["reason"] == "直接覆盖关键退款时效"
    assert case["judge_details"]["context_recall"][0]["attributed"] == 1
    assert case["judge_details"]["faithfulness"][0]["verdict"] == 1
    assert case["judge_details"]["answer_relevancy"]["generated_questions"][0]["similarity"] == 0.92
    assert case["retrieval_trace"]["citations"][0]["evidence_ids"] == ["E1"]


def test_write_run_handles_non_primitive_trace_values(tmp_path: Path) -> None:
    """write_run 遇到未转换的 Pydantic 模型兜底序列化，绝不丢失跑批产物。"""

    write_run(
        out_dir=tmp_path,
        run_id="20261205T140001Z",
        judge_model="m",
        summary={"count": 1, "scored": 1},
        results=[
            CaseResult(
                id="c1",
                type="t",
                question="q",
                cp=1.0,
                cr=1.0,
                retrieval_trace={
                    "citations": [
                        ResearchCitation(text="ok", evidence_ids=["E1"], status="supported")
                    ]
                },
            )
        ],
        status="ok",
    )
    payload = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert payload["cases"][0]["retrieval_trace"]["citations"][0]["status"] == "supported"


@pytest.mark.asyncio
async def test_side_evidence_flushes_incremental_results_while_running(tmp_path: Path) -> None:
    """RAGAS 跑批每完成一题即原子增量落盘 results.json，运行中途打开抽屉立即可见结果。"""

    first_done = asyncio.Event()
    allow_second = asyncio.Event()
    observed_mid_run: dict[str, Any] = {}

    class _SlowJudge:
        model = "fake-inc-judge"

        async def context_precision(
            self, *, question: str, contexts: list[str], reference: str
        ) -> float:
            if "第2题" in question:
                await first_done.wait()
                observed_mid_run.update(
                    json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
                )
                allow_second.set()
            return 1.0

        async def context_recall(
            self, *, question: str, contexts: list[str], reference: str
        ) -> float:
            return 1.0

    async def fake_retrieve(q: str) -> RetrievalBundle:
        return RetrievalBundle(contexts=[f"ctx for {q}"], trace={"endpoint": "retrieve"}, chunks=[])

    # 用后台监视器等待第 1 题写盘，再放行第 2 题
    async def _watch_and_release() -> None:
        for _ in range(100):
            res_path = tmp_path / "results.json"
            if res_path.is_file():
                data = json.loads(res_path.read_text(encoding="utf-8"))
                if len(data.get("cases") or []) >= 1:
                    first_done.set()
                    return
            await asyncio.sleep(0.02)
        first_done.set()

    watcher = asyncio.create_task(_watch_and_release())
    res = await run_multi_endpoint_side_evidence(
        cases=[
            {"id": "c1", "type": "factual", "question": "第1题", "reference": "r1"},
            {"id": "c2", "type": "factual", "question": "第2题", "reference": "r2"},
        ],
        judge=_SlowJudge(),  # type: ignore[arg-type]
        retrievers={"retrieve": fake_retrieve},
        endpoints=["retrieve"],
        out_dir=tmp_path,
        run_id="20261205T160000Z",
        concurrency=2,
        metrics_parallel=False,
    )
    await watcher
    assert res["status"] == "ok"
    assert len(observed_mid_run.get("cases") or []) >= 1
    assert observed_mid_run["cases"][0]["id"] == "c1"


@pytest.mark.asyncio
async def test_eval_run_cases_defaults_to_single_stage_with_cross_stage_scores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """标准评测题目明细默认只返回最新单阶段正文，同时提供全阶段轻量 cross_stage_scores。"""

    from app.api.routes import console_eval as ce

    run_id = "20261205T160001Z-abc123"
    run_dir = tmp_path / run_id
    for st, h1 in (("stage1", 0.0), ("stage2", 1.0)):
        st_dir = run_dir / st
        st_dir.mkdir(parents=True, exist_ok=True)
        (st_dir / "results.json").write_text(
            json.dumps(
                {
                    "cases": [
                        {
                            "id": "q1",
                            "type": "factual",
                            "hit_at_1": h1,
                            "hit_at_k": 1.0,
                            "full_hit_at_k": 1.0,
                            "reciprocal_rank": 1.0 if h1 else 0.5,
                            "ndcg_at_k": 1.0,
                            "delivered_tokens": 100,
                            "latency_ms": 50.0,
                            "returned": [{"document": "doc_a", "start": 0, "end": 10}],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

    class _FakeRun:
        id = run_id
        dataset_id = "fake-ds"
        stages = ["stage1", "stage2"]
        summary_metrics: dict[str, Any] = {}

    class _FakeDB:
        async def get(self, model: Any, pk: Any) -> Any:
            if pk == run_id:
                return _FakeRun()
            return None

    monkeypatch.setattr(ce, "EVAL_SUBSYSTEM_RUNS_ROOT", tmp_path)
    monkeypatch.setattr(ce, "_load_corpus_text_map", lambda _ds: {"doc_a": "0123456789abcdef"})

    resp_default = await ce.get_eval_run_cases(
        run_id=run_id,
        stage=None,
        include_all=False,
        identity=None,  # type: ignore[arg-type]
        db=_FakeDB(),  # type: ignore[arg-type]
    )
    data = resp_default.data
    assert data is not None
    assert data["stages"] == ["stage1", "stage2"]
    assert data["active_stage"] == "stage2"
    assert list(data["stages_cases"].keys()) == ["stage2"]
    assert [row["stage"] for row in data["cross_stage_scores"]["q1"]] == ["stage1", "stage2"]

    resp_s1 = await ce.get_eval_run_cases(
        run_id=run_id,
        stage="stage1",
        include_all=False,
        identity=None,  # type: ignore[arg-type]
        db=_FakeDB(),  # type: ignore[arg-type]
    )
    assert resp_s1.data is not None
    assert resp_s1.data["active_stage"] == "stage1"
    assert list(resp_s1.data["stages_cases"].keys()) == ["stage1"]
