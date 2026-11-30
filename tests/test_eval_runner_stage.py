"""app/eval 单阶段跑批（Stage 0 / Stage 1）与切片区间转换的单元测试（零 PG / ES / LLM 依赖）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.eval.dataset import EvalDataset, EvalQuestion, compute_corpus_hash
from app.eval.runner import convert_retrieved_chunks, run_stage
from app.eval.scoring import AnswerUnit
from tests.test_eval_isolation import _FakeIsolationBackend


def test_convert_retrieved_chunks_resolves_text_spans_and_table_row_parent_span() -> None:
    """普通切片按原文定位 [start, end)；table_row 继承所属整表原文区间。"""

    doc_text = (
        "# 产品手册\n\n"
        "## 参数总览\n\n"
        "本章节介绍核心参数。\n\n"
        "| 型号 | 价格 |\n"
        "| --- | --- |\n"
        "| XR-2000 | 1999 |\n\n"
        "## 售后说明\n\n"
        "质保两年。\n"
    )
    corpus = {"manual": doc_text}
    doc_id_to_stem = {"evaldoc-1": "manual"}

    raw_chunks = [
        {
            "chunk_id": "c-text",
            "document_id": "evaldoc-1",
            "content": "本章节介绍核心参数。",
            "heading_path": "产品手册 > 参数总览",
            "chunk_type": "text",
        },
        {
            "chunk_id": "c-row",
            "document_id": "evaldoc-1",
            "content": "型号=XR-2000 | 价格=1999",
            "heading_path": "产品手册 > 参数总览",
            "chunk_type": "table_row",
        },
    ]

    converted = convert_retrieved_chunks(
        raw_chunks,
        corpus=corpus,
        doc_id_to_stem=doc_id_to_stem,
    )
    assert len(converted) == 2

    text_chunk, row_chunk = converted
    assert text_chunk.document == "manual"
    assert text_chunk.start is not None and text_chunk.end is not None
    assert doc_text[text_chunk.start : text_chunk.end] == "本章节介绍核心参数。"

    assert row_chunk.document == "manual"
    assert row_chunk.chunk_type == "table_row"
    assert row_chunk.parent_span is not None
    table_slice = doc_text[row_chunk.parent_span[0] : row_chunk.parent_span[1]]
    assert "| 型号 | 价格 |" in table_slice
    assert "| XR-2000 | 1999 |" in table_slice
    assert "质保两年" not in table_slice


@pytest.mark.asyncio
async def test_run_stage_0_and_1_archive_environment_results_and_report(tmp_path: Path) -> None:
    """Stage 0 (size+vector) 与 Stage 1 (structure+vector) 均可跑通并产出三件归档。"""

    doc_text = (
        "# 架构指南\n\n"
        "## 切块策略\n\n"
        "固定切块按窗口切分，结构化切块按标题边界切分。\n\n"
        "## 价格表\n\n"
        "| 套餐 | 费用 |\n"
        "| --- | --- |\n"
        "| Pro | 99 |\n"
    )
    corpus = {"guide": doc_text}
    c_hash = compute_corpus_hash(corpus)

    sec_start = doc_text.index("## 切块策略")
    sec_end = doc_text.index("## 价格表")
    tbl_start = doc_text.index("| 套餐 | 费用 |")
    tbl_end = len(doc_text.rstrip())

    dataset = EvalDataset(
        k=5,
        corpus_hash=c_hash,
        questions=(
            EvalQuestion(
                id="q1",
                type="concept",
                query="结构化切块怎么切分？",
                relevant=(AnswerUnit(document="guide", start=sec_start, end=sec_end, heading_path="架构指南 > 切块策略"),),
            ),
            EvalQuestion(
                id="q2",
                type="table_lookup",
                query="Pro 套餐多少钱？",
                relevant=(AnswerUnit(document="guide", start=tbl_start, end=tbl_end, heading_path="架构指南 > 价格表"),),
            ),
            EvalQuestion(
                id="q3",
                type="absent",
                query="火星基地怎么建？",
                relevant=(),
            ),
        ),
    )

    backend = _FakeIsolationBackend()
    observed_calls: list[dict[str, Any]] = []

    async def fake_retrieve(
        *,
        tenant_id: str,
        kb_ids: list[str],
        query: str,
        options: Any,
        query_variant: str,
        index_name: str,
    ) -> dict[str, Any]:
        observed_calls.append(
            {
                "tenant_id": tenant_id,
                "kb_ids": list(kb_ids),
                "query": query,
                "mode": options.mode,
                "top_k": options.top_k,
                "fold_to_sections": options.fold_to_sections,
                "expand_table_rows": options.expand_table_rows,
                "rerank": options.rerank,
                "query_variant": query_variant,
                "index_name": index_name,
            }
        )
        doc_id = next(iter(backend.docs))
        for did, d in backend.docs.items():
            if d.kb_id == kb_ids[0]:
                doc_id = did
                break
        if "结构化切块" in query:
            chunks = [
                {
                    "chunk_id": f"{kb_ids[0]}-c1",
                    "document_id": doc_id,
                    "content": "固定切块按窗口切分，结构化切块按标题边界切分。",
                    "heading_path": "架构指南 > 切块策略",
                    "chunk_type": "text",
                }
            ]
        elif "Pro" in query:
            chunks = [
                {
                    "chunk_id": f"{kb_ids[0]}-c2",
                    "document_id": doc_id,
                    "content": "套餐=Pro | 费用=99",
                    "heading_path": "架构指南 > 价格表",
                    "chunk_type": "table_row",
                }
            ]
        else:
            chunks = []
        return {
            "query": query,
            "kb_ids": kb_ids,
            "retrieved_chunks": chunks,
            "metadata": {"retrieval": {"mode": options.mode, "degraded": False}},
        }

    out_s0 = tmp_path / "stage0"
    out_s1 = tmp_path / "stage1"

    res_s0 = await run_stage(
        "stage0",
        dataset,
        corpus,
        dataset_id="unit-bench",
        tenant_id="dev-eval-tenant",
        output_dir=out_s0,
        isolation_backend=backend,
        retrieve_fn=fake_retrieve,
    )
    res_s1 = await run_stage(
        "stage1",
        dataset,
        corpus,
        dataset_id="unit-bench",
        tenant_id="dev-eval-tenant",
        output_dir=out_s1,
        isolation_backend=backend,
        retrieve_fn=fake_retrieve,
    )

    assert res_s0.stage == "stage0"
    assert res_s0.split_strategy == "size"
    assert res_s0.summary.hit_at_1 == pytest.approx(1.0)
    assert res_s1.stage == "stage1"
    assert res_s1.split_strategy == "structure"
    assert res_s1.summary.hit_at_1 == pytest.approx(1.0)

    # 两次阶段各自使用独立的 kb_id 与 index_name，且均为 vector + direct + 不折叠
    s0_calls = [c for c in observed_calls if c["index_name"].endswith("_size")]
    s1_calls = [c for c in observed_calls if c["index_name"].endswith("_structure")]
    assert len(s0_calls) == 3
    assert len(s1_calls) == 3
    assert s0_calls[0]["kb_ids"] != s1_calls[0]["kb_ids"]
    for call in observed_calls:
        assert call["mode"] == "vector"
        assert call["fold_to_sections"] is False
        assert call["expand_table_rows"] is False
        assert call["rerank"] is False
        assert call["query_variant"] == "direct"

    # 归档三件套齐全且内容完整
    for out_dir, expected_strategy in ((out_s0, "size"), (out_s1, "structure")):
        env_data = json.loads((out_dir / "environment.json").read_text(encoding="utf-8"))
        res_data = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
        report_md = (out_dir / "report.md").read_text(encoding="utf-8")

        assert env_data["split_strategy"] == expected_strategy
        assert env_data["corpus_hash"] == c_hash
        assert res_data["summary"]["ranking"]["hit_at_1"] == pytest.approx(1.0)
        assert len(res_data["cases"]) == 3
        assert "hit@1" in report_md
        assert expected_strategy in report_md


def test_cli_run_stage_parses_args_and_rejects_unsupported_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI run-stage 正确解析参数并调用执行器，同时拒绝超出范围的阶段。"""
    from app.eval import cli
    from app.eval.runner import get_stage_spec

    with pytest.raises(ValueError, match="不支持的评测阶段"):
        get_stage_spec("stage99")

    q_path = tmp_path / "questions.json"
    c_dir = tmp_path / "corpus"
    c_dir.mkdir()
    (c_dir / "doc_a.md").write_text("# 标题\n\n## 节\n正文内容。\n", encoding="utf-8")
    q_path.write_text(
        json.dumps(
            {
                "k": 5,
                "questions": [
                    {
                        "id": "q1",
                        "type": "concept",
                        "query": "正文是什么",
                        "relevant": [{"document": "doc_a", "start": 0, "end": 16}],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    captured: dict[str, Any] = {}

    async def _fake_run_stage_cli(args: Any) -> int:
        captured["stage"] = args.stage
        captured["dataset_id"] = args.dataset_id
        captured["rebuild"] = args.rebuild
        captured["output_dir"] = str(args.output_dir)
        print(json.dumps({"stage": args.stage, "ok": True}))
        return 0

    monkeypatch.setattr(cli, "_run_stage_async", _fake_run_stage_cli)
    out_dir = tmp_path / "out"
    rc = cli.main(
        [
            "run-stage",
            "--stage",
            "stage1",
            "--dataset-id",
            "demo",
            "--questions",
            str(q_path),
            "--corpus",
            str(c_dir),
            "--output-dir",
            str(out_dir),
            "--rebuild",
        ]
    )
    assert rc == 0
    assert captured == {
        "stage": "stage1",
        "dataset_id": "demo",
        "rebuild": True,
        "output_dir": str(out_dir),
    }
    assert json.loads(capsys.readouterr().out)["stage"] == "stage1"


def test_stage_specs_cover_stage_0_through_6_single_variable_progression() -> None:
    """Stage 0~6 配置按单变量递进展开。"""
    from app.eval.runner import get_stage_spec

    s0 = get_stage_spec("0")
    s1 = get_stage_spec("stage1")
    s2 = get_stage_spec("stage-2")
    s3 = get_stage_spec("stage_3")
    s4 = get_stage_spec("stage4")
    s5 = get_stage_spec("stage5")
    s6 = get_stage_spec("stage6")

    assert (s0.split_strategy, s0.chunk_size, s0.mode) == ("size", 800, "vector")
    assert (s1.split_strategy, s1.chunk_size, s1.mode) == ("structure", 512, "vector")
    assert (s2.mode, s2.rerank, s2.fold_to_sections) == ("hybrid", False, False)
    assert (s3.mode, s3.rerank, s3.fold_to_sections) == ("hybrid", True, False)
    assert (s4.mode, s4.rerank, s4.fold_to_sections, s4.expand_table_rows) == ("hybrid", True, True, True)
    assert (s5.query_variant, s5.decompose) == ("rewrite", False)
    assert (s6.query_variant, s6.decompose, s6.fold_to_sections, s6.rerank) == ("direct", True, True, True)


@pytest.mark.asyncio
async def test_run_stage_5_and_6_track_model_calls_cost_and_degraded_rate(tmp_path: Path) -> None:
    """Stage 5 (rewrite) 与 Stage 6 (decompose) 正确统计模型调用次数、预估成本与降级率。"""
    doc_text = "# 手册\n\n## 限制\n单库上限 1000 篇。\n"
    corpus = {"manual": doc_text}
    span_start = doc_text.index("## 限制")
    span_end = len(doc_text.rstrip())
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="q1",
                type="fact",
                query="单库上限是多少？",
                relevant=(AnswerUnit(document="manual", start=span_start, end=span_end),),
            ),
            EvalQuestion(
                id="q2",
                type="fact",
                query="另一个限制是什么？",
                relevant=(AnswerUnit(document="manual", start=span_start, end=span_end),),
            ),
        ),
    )
    backend = _FakeIsolationBackend()

    async def fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        doc_id = next(did for did, d in backend.docs.items() if d.kb_id == kwargs["kb_ids"][0])
        is_q2 = "另一个" in kwargs["query"]
        return {
            "query": kwargs["query"],
            "kb_ids": kwargs["kb_ids"],
            "retrieved_chunks": [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "content": "单库上限 1000 篇。",
                    "heading_path": "手册 > 限制",
                    "chunk_type": "text",
                }
            ],
            "metadata": {
                "retrieval": {
                    "mode": kwargs["options"].mode,
                    "degraded": is_q2,
                    "rerank": None if is_q2 else {"applied": True, "candidates": 10},
                    "query_optimization": {
                        "rewrite_applied": True,
                        "recall_queries": [kwargs["query"], kwargs["query"] + " 改写"],
                    },
                }
            },
        }

    async def fake_decompose(
        *,
        tenant_id: str,
        kb_ids: list[str],
        query: str,
        options: Any,
        index_name: str,
        on_rerank: Any = None,
    ) -> dict[str, Any]:
        doc_id = next(did for did, d in backend.docs.items() if d.kb_id == kb_ids[0])
        # 每题分解为 2 个子查询，各自触发一次重排
        if on_rerank is not None:
            on_rerank()
            on_rerank()
        return {
            "query": query,
            "kb_ids": kb_ids,
            "retrieved_chunks": [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "content": "单库上限 1000 篇。",
                    "heading_path": "手册 > 限制",
                    "chunk_type": "text",
                }
            ],
            "metadata": {
                "retrieval": {
                    "mode": options.mode,
                    "degraded": False,
                    "decomposition": {
                        "points": ["p1", "p2"],
                        "queries": [query + " 子1", query + " 子2"],
                    },
                }
            },
        }

    res5 = await run_stage(
        "stage5",
        dataset,
        corpus,
        dataset_id="s5-bench",
        output_dir=tmp_path / "s5",
        isolation_backend=backend,
        retrieve_fn=fake_retrieve,
    )
    assert res5.operational["degraded_count"] == 1
    assert res5.operational["degraded_rate"] == pytest.approx(0.5)
    assert res5.operational["model_calls"] == {"embedding": 4, "rerank": 1, "llm": 2}
    assert res5.operational["estimated_cost_usd"] > 0

    res6 = await run_stage(
        "stage6",
        dataset,
        corpus,
        dataset_id="s6-bench",
        output_dir=tmp_path / "s6",
        isolation_backend=backend,
        decompose_fn=fake_decompose,
    )
    assert res6.operational["degraded_count"] == 0
    assert res6.operational["model_calls"] == {"embedding": 4, "rerank": 4, "llm": 2}
    assert res6.operational["estimated_cost_usd"] > 0


