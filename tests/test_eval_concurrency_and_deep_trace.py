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
