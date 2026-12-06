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
                relevant=(
                    AnswerUnit(
                        document="guide",
                        start=sec_start,
                        end=sec_end,
                        heading_path="架构指南 > 切块策略",
                    ),
                ),
            ),
            EvalQuestion(
                id="q2",
                type="table_lookup",
                query="Pro 套餐多少钱？",
                relevant=(
                    AnswerUnit(
                        document="guide",
                        start=tbl_start,
                        end=tbl_end,
                        heading_path="架构指南 > 价格表",
                    ),
                ),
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


def test_stage_specs_cover_stage_0_through_7_single_variable_progression() -> None:
    """Stage 0~7 配置按单变量递进展开。"""
    from app.eval.runner import get_stage_spec

    s0 = get_stage_spec("0")
    s1 = get_stage_spec("stage1")
    s2 = get_stage_spec("stage-2")
    s3 = get_stage_spec("stage_3")
    s4 = get_stage_spec("stage4")
    s5 = get_stage_spec("stage5")
    s6 = get_stage_spec("stage6")
    s7 = get_stage_spec("stage7")

    assert (s0.split_strategy, s0.chunk_size, s0.chunk_overlap, s0.mode) == (
        "size",
        512,
        50,
        "vector",
    )
    assert (s1.split_strategy, s1.chunk_size, s1.chunk_overlap, s1.mode) == (
        "structure",
        512,
        50,
        "vector",
    )
    assert (s2.mode, s2.rerank, s2.fold_to_sections) == ("hybrid", False, False)
    assert (s3.mode, s3.rerank, s3.fold_to_sections) == ("hybrid", True, False)
    assert (s4.mode, s4.rerank, s4.fold_to_sections, s4.expand_table_rows) == (
        "hybrid",
        True,
        True,
        True,
    )
    assert (s5.query_variant, s5.decompose, s5.research) == ("rewrite", False, False)
    assert (s6.query_variant, s6.decompose, s6.research, s6.fold_to_sections, s6.rerank) == (
        "direct",
        True,
        False,
        True,
        True,
    )
    assert (
        s7.stage,
        s7.split_strategy,
        s7.chunk_size,
        s7.chunk_overlap,
        s7.mode,
        s7.fold_to_sections,
        s7.expand_table_rows,
        s7.rerank,
        s7.query_variant,
        s7.decompose,
        s7.research,
    ) == (
        "stage7",
        "structure",
        512,
        50,
        "hybrid",
        True,
        True,
        True,
        "direct",
        False,
        True,
    )
    assert "Stage 7" in s7.name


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


@pytest.mark.asyncio
async def test_run_stage_5_records_query_optimization_snapshot_and_actual_rerank_calls(
    tmp_path: Path,
) -> None:
    """Stage 5 逐题归档 query_optimization 快照，并优先按 rerank.calls 如实累计重排调用次数。"""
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
                type="noisy_context",
                query="口语问法，单库上限是多少？",
                relevant=(AnswerUnit(document="manual", start=span_start, end=span_end),),
            ),
            EvalQuestion(
                id="q2",
                type="exact_code",
                query="单库上限",
                relevant=(AnswerUnit(document="manual", start=span_start, end=span_end),),
            ),
            EvalQuestion(
                id="q3",
                type="fact",
                query="配额用尽时的查询",
                relevant=(AnswerUnit(document="manual", start=span_start, end=span_end),),
            ),
            EvalQuestion(
                id="q4",
                type="fact",
                query="旧响应口径不带 calls 字段",
                relevant=(AnswerUnit(document="manual", start=span_start, end=span_end),),
            ),
            EvalQuestion(
                id="q5",
                type="noisy_context",
                query="不要看旧版单库限额，只查新版单库上限是多少？",
                relevant=(AnswerUnit(document="manual", start=span_start, end=span_end),),
            ),
        ),
    )
    backend = _FakeIsolationBackend()
    returned_q_opts: list[dict[str, Any]] = []

    async def fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        doc_id = next(did for did, d in backend.docs.items() if d.kb_id == kwargs["kb_ids"][0])
        query = kwargs["query"]
        if "口语问法" in query:
            q_opt: dict[str, Any] = {
                "rewrite_applied": True,
                "action": "expand",
                "effective_query": "单库文档数量上限",
                "recall_queries": [query, "单库文档数量上限"],
                "rerank_queries": [query, "单库文档数量上限"],
            }
            rerank_meta: dict[str, Any] = {"applied": True, "calls": 2, "candidates": 10}
            degraded = False
        elif "不要看旧版" in query:
            q_opt = {
                "rewrite_applied": True,
                "action": "denoise",
                "effective_query": "新版单库文档数量上限",
                "recall_queries": ["新版单库文档数量上限"],
                "rerank_queries": ["新版单库文档数量上限"],
            }
            rerank_meta = {"applied": True, "calls": 1, "candidates": 10}
            degraded = False
        elif query == "单库上限":
            q_opt = {
                "rewrite_applied": True,
                "action": "keep",
                "effective_query": query,
                "recall_queries": [query],
                "rerank_queries": [query],
            }
            rerank_meta = {"applied": True, "calls": 1, "candidates": 10}
            degraded = False
        elif "配额用尽" in query:
            q_opt = {
                "rewrite_applied": True,
                "action": "keep",
                "effective_query": query,
                "recall_queries": [query],
                "rerank_queries": [query],
            }
            rerank_meta = {"applied": False, "calls": 0, "candidates": 0}
            degraded = True
        else:
            q_opt = {
                "rewrite_applied": True,
                "action": "keep",
                "effective_query": query,
                "recall_queries": [query],
                "rerank_queries": [query],
            }
            rerank_meta = {"applied": True, "candidates": 10}
            degraded = False

        returned_q_opts.append(q_opt)
        return {
            "query": query,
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
                    "degraded": degraded,
                    "rerank": rerank_meta,
                    "query_optimization": q_opt,
                }
            },
        }

    out_dir = tmp_path / "s5_dual"
    res = await run_stage(
        "stage5",
        dataset,
        corpus,
        dataset_id="s5-dual",
        output_dir=out_dir,
        isolation_backend=backend,
        retrieve_fn=fake_retrieve,
    )

    # rerank_calls: q1(2) + q2(1) + q3(0) + q4(fallback 1) + q5(denoise 1) = 5
    # embedding_calls: q1(2) + q2(1) + q3(1) + q4(1) + q5(denoise 1) = 6
    # llm_calls: 5
    assert res.operational["model_calls"] == {"embedding": 6, "rerank": 5, "llm": 5}
    assert res.operational["degraded_count"] == 1

    # 事后修改响应里的原 dict 不应影响已归档快照
    returned_q_opts[0]["action"] = "mutated"

    archived = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in archived["cases"]}
    assert by_id["q1"]["query_optimization"] == {
        "rewrite_applied": True,
        "action": "expand",
        "effective_query": "单库文档数量上限",
        "recall_queries": ["口语问法，单库上限是多少？", "单库文档数量上限"],
        "rerank_queries": ["口语问法，单库上限是多少？", "单库文档数量上限"],
    }
    assert by_id["q2"]["query_optimization"]["action"] == "keep"
    assert by_id["q3"]["query_optimization"]["action"] == "keep"
    assert by_id["q4"]["query_optimization"]["action"] == "keep"
    assert by_id["q5"]["query_optimization"] == {
        "rewrite_applied": True,
        "action": "denoise",
        "effective_query": "新版单库文档数量上限",
        "recall_queries": ["新版单库文档数量上限"],
        "rerank_queries": ["新版单库文档数量上限"],
    }


def test_cli_run_stage_and_run_ladder_wire_eval_runtime_before_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """离线评测 CLI 在执行 run-stage 与 run-ladder 前必须加载运行时配置并注入模型角色解析器，离线命令不执行。"""
    from contextlib import asynccontextmanager

    from app.db import session_factory as sf_mod
    from app.eval import cli
    from app.eval.budget import estimate_ladder_budget
    from app.eval.isolation import EvalIsolationScope, PreparedEvalScope
    from app.eval.ladder import LadderRunResult
    from app.eval.runner import StageRunResult
    from app.eval.scoring import ScoreSummary
    from app.providers import llm as llm_module
    from app.services import model_config_service, runtime_settings

    monkeypatch.setattr(llm_module, "_role_resolver", None)
    override_calls: list[str] = []
    monkeypatch.setattr(
        runtime_settings,
        "ensure_runtime_overrides",
        lambda: override_calls.append("called"),
    )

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

    # 离线 validate 命令既不加载运行时配置也不注入角色解析器
    assert cli.main(["validate", "--questions", str(q_path), "--corpus", str(c_dir)]) == 0
    assert override_calls == []
    assert llm_module._role_resolver is None

    class _FakeCLISession:
        def __init__(self) -> None:
            self.added: list[Any] = []
            self.committed = 0

        def add(self, obj: Any) -> None:
            self.added.append(obj)

        async def execute(self, _stmt: Any) -> Any:
            return None

        async def commit(self) -> None:
            self.committed += 1

    fake_cli_db = _FakeCLISession()

    @asynccontextmanager
    async def _fake_session():
        yield fake_cli_db

    monkeypatch.setattr(sf_mod, "async_session_factory", lambda: _fake_session)

    observed_in_stage: list[tuple[Any, int]] = []
    observed_in_ladder: list[tuple[Any, int]] = []

    dummy_summary = ScoreSummary(
        count=1,
        total_cases=1,
        k=5,
        hit_at_1=1.0,
        hit_at_k=1.0,
        mrr=1.0,
        recall_at_k=1.0,
        cp_at_k=1.0,
        cr_at_k=1.0,
        cp_denominator_note="unique_returned_chunks_in_top_k",
        cr_denominator_note="golden_answer_units_count",
        avg_delivered_chars=10.0,
        avg_delivered_tokens=5.0,
    )
    dummy_scope = EvalIsolationScope(
        dataset_id="demo",
        split_strategy="structure",
        tenant_id="dev",
        kb_id="eval-demo-structure",
        index_name="rag_chunks_eval_demo_structure",
        chunk_size=512,
    )

    async def _fake_run_stage(*_args: Any, **_kwargs: Any) -> StageRunResult:
        observed_in_stage.append((llm_module._role_resolver, len(override_calls)))
        return StageRunResult(
            stage="stage5",
            stage_name="Stage 5",
            dataset_id="demo",
            split_strategy="structure",
            prepared_scope=PreparedEvalScope(
                scope=dummy_scope,
                reused=True,
                indexed_docs=0,
                deleted_counts={},
                doc_id_to_stem={},
            ),
            summary=dummy_summary,
            case_scores=(),
            operational={},
            environment={},
        )

    async def _fake_run_ladder(*_args: Any, **_kwargs: Any) -> LadderRunResult:
        observed_in_ladder.append((llm_module._role_resolver, len(override_calls)))
        return LadderRunResult(
            dataset_id="demo",
            corpus_hash="abcd12345678",
            stages=("stage5",),
            stage_results=(),
            budget_estimate=estimate_ladder_budget(["stage5"], question_count=1),
            comparability={},
            small2big_delta=None,
            report_markdown="",
        )

    monkeypatch.setattr(cli, "run_stage", _fake_run_stage)
    monkeypatch.setattr(cli, "run_ladder", _fake_run_ladder)

    rc_stage = cli.main(
        [
            "run-stage",
            "--stage",
            "stage5",
            "--dataset-id",
            "demo",
            "--questions",
            str(q_path),
            "--corpus",
            str(c_dir),
            "--output-dir",
            str(tmp_path / "stage_out"),
        ]
    )
    assert rc_stage == 0
    assert observed_in_stage == [(model_config_service.role_endpoint, 1)]

    monkeypatch.setattr(llm_module, "_role_resolver", None)

    rc_ladder = cli.main(
        [
            "run-ladder",
            "--select",
            "stage5",
            "--dataset-id",
            "demo",
            "--questions",
            str(q_path),
            "--corpus",
            str(c_dir),
            "--output-dir",
            str(tmp_path / "ladder_out"),
            "--confirm-budget",
        ]
    )
    assert rc_ladder == 0
    assert observed_in_ladder == [(model_config_service.role_endpoint, 2)]


@pytest.mark.asyncio
async def test_run_stage_6_computes_dual_view_delivered_summary_records_decomposition_and_rerank_calls(
    tmp_path: Path,
) -> None:
    """Stage 6 产出 @k=5 主口径与 @delivered 完整口径对照，归档 decomposition，且优先按 rerank.calls 计账。"""
    doc_text = (
        "# 手册\n\n"
        "## 要点一\n这是第一条核心规则内容。\n\n"
        "## 要点二\n这是第二条核心规则内容。\n\n"
        "## 要点三\n这是第三条核心规则内容。\n\n"
        "## 干扰节\n无关背景信息。\n"
    )
    corpus = {"manual": doc_text}
    s1 = doc_text.index("## 要点一")
    e1 = doc_text.index("## 要点二")
    s2 = doc_text.index("## 要点二")
    e2 = doc_text.index("## 要点三")
    s3 = doc_text.index("## 要点三")
    e3 = doc_text.index("## 干扰节")

    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="q_multi",
                type="cross_doc_compound",
                query="同时说明要点一、要点二和要点三",
                relevant=(
                    AnswerUnit(document="manual", start=s1, end=e1, heading_path="手册 > 要点一"),
                    AnswerUnit(document="manual", start=s2, end=e2, heading_path="手册 > 要点二"),
                    AnswerUnit(document="manual", start=s3, end=e3, heading_path="手册 > 要点三"),
                ),
            ),
            EvalQuestion(
                id="q_single",
                type="fact",
                query="要点一是什么",
                relevant=(
                    AnswerUnit(document="manual", start=s1, end=e1, heading_path="手册 > 要点一"),
                ),
            ),
        ),
    )
    backend = _FakeIsolationBackend()
    returned_decomps: list[dict[str, Any]] = []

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
        if "要点三" in query:
            decomp: dict[str, Any] = {
                "action": "decompose",
                "queries": ["要点一规则", "要点二规则", "要点三规则"],
            }
            returned_decomps.append(decomp)
            # 前 5 条只含要点一与要点二 + 3 条干扰；第 6 条重复要点一；第 7 条含要点三
            chunks = [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "content": "这是第一条核心规则内容。",
                    "heading_path": "手册 > 要点一",
                    "chunk_type": "text",
                },
                {
                    "chunk_id": "n1",
                    "document_id": doc_id,
                    "content": "无关背景信息。",
                    "heading_path": "手册 > 干扰节",
                    "chunk_type": "text",
                },
                {
                    "chunk_id": "n2",
                    "document_id": doc_id,
                    "content": "无关背景信息。",
                    "heading_path": "手册 > 干扰节",
                    "chunk_type": "text",
                },
                {
                    "chunk_id": "c2",
                    "document_id": doc_id,
                    "content": "这是第二条核心规则内容。",
                    "heading_path": "手册 > 要点二",
                    "chunk_type": "text",
                },
                {
                    "chunk_id": "n3",
                    "document_id": doc_id,
                    "content": "无关背景信息。",
                    "heading_path": "手册 > 干扰节",
                    "chunk_type": "text",
                },
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "content": "这是第一条核心规则内容。",
                    "heading_path": "手册 > 要点一",
                    "chunk_type": "text",
                },
                {
                    "chunk_id": "c3",
                    "document_id": doc_id,
                    "content": "这是第三条核心规则内容。",
                    "heading_path": "手册 > 要点三",
                    "chunk_type": "text",
                },
            ]
            # 模拟新返回体：metadata.retrieval.rerank.calls = 3（即使 on_rerank 未调用也按 calls 记账）
            return {
                "query": query,
                "kb_ids": kb_ids,
                "retrieved_chunks": chunks,
                "metadata": {
                    "retrieval": {
                        "mode": options.mode,
                        "degraded": False,
                        "rerank": {"applied": True, "calls": 3},
                        "decomposition": decomp,
                    }
                },
            }

        decomp = {"action": "direct", "queries": [query]}
        returned_decomps.append(decomp)
        if on_rerank is not None:
            on_rerank()
        return {
            "query": query,
            "kb_ids": kb_ids,
            "retrieved_chunks": [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "content": "这是第一条核心规则内容。",
                    "heading_path": "手册 > 要点一",
                    "chunk_type": "text",
                }
            ],
            "metadata": {
                "retrieval": {
                    "mode": options.mode,
                    "degraded": False,
                    "decomposition": decomp,
                }
            },
        }

    out_dir = tmp_path / "stage6_dual"
    res = await run_stage(
        "stage6",
        dataset,
        corpus,
        dataset_id="s6-dual",
        output_dir=out_dir,
        isolation_backend=backend,
        decompose_fn=fake_decompose,
    )

    # @k=5 主口径：q_multi R=2/3, full_hit=0; q_single R=1, full_hit=1
    assert res.summary.recall_at_k == pytest.approx(5.0 / 6.0)
    assert res.summary.full_hit_at_k == pytest.approx(0.5)

    # @delivered 完整去重口径：q_multi 6 条去重切片覆盖全部 3 单元，q_single 1 条覆盖 1 单元
    assert res.delivered_summary is not None
    assert res.delivered_metrics is not None
    assert res.delivered_summary.recall_at_k == pytest.approx(1.0)
    assert res.delivered_summary.full_hit_at_k == pytest.approx(1.0)
    assert res.delivered_metrics["recall_at_delivered"] == pytest.approx(1.0)
    assert res.delivered_metrics["full_hit_at_delivered"] == pytest.approx(1.0)
    assert res.delivered_metrics["avg_delivered_chunks"] == pytest.approx(3.5)
    assert res.summary.avg_delivered_tokens is not None
    assert res.delivered_metrics["avg_delivered_tokens"] > res.summary.avg_delivered_tokens

    # rerank_calls: 3 (rerank.calls) + 1 (on_rerank fallback) = 4
    # embedding_calls: 3 (sub_queries) + 1 = 4; llm_calls = 2
    assert res.operational["model_calls"] == {"embedding": 4, "rerank": 4, "llm": 2}

    # 事后修改原 dict 不污染已归档快照
    returned_decomps[0]["action"] = "mutated"

    results_json = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    assert results_json["summary"]["ranking"]["full_hit_at_5"] == pytest.approx(0.5)
    assert "delivered_summary" in results_json
    assert results_json["delivered_summary"]["ranking"][
        f"full_hit_at_{res.delivered_summary.k}"
    ] == pytest.approx(1.0)
    assert results_json["delivered_metrics"]["avg_delivered_chunks"] == pytest.approx(3.5)
    cases_by_id = {c["id"]: c for c in results_json["cases"]}
    assert cases_by_id["q_multi"]["decomposition"] == {
        "action": "decompose",
        "queries": ["要点一规则", "要点二规则", "要点三规则"],
    }
    assert cases_by_id["q_single"]["decomposition"] == {
        "action": "direct",
        "queries": ["要点一是什么"],
    }

    report_md = (out_dir / "report.md").read_text(encoding="utf-8")
    for token in (
        "full_hit@5",
        "@k=5",
        "@delivered",
        "R@delivered",
        "full_hit@delivered",
        "avg_delivered_chunks",
        "avg_delivered_tokens",
        "cross_doc_compound",
    ):
        assert token in report_md


@pytest.mark.asyncio
async def test_run_stage_6_default_decompose_passes_write_trace_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """默认 Stage 6 路径直接向 decompose_gate.decompose_retrieve 传入 write_trace=False。"""

    from app.services import decompose_gate

    doc_text = "# 手册\n\n## 要点一\n这是第一条核心规则内容。\n"
    corpus = {"manual": doc_text}
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="q1",
                type="fact",
                query="要点一是什么",
                relevant=(AnswerUnit(document="manual", start=0, end=len(doc_text.rstrip())),),
            ),
        ),
    )
    backend = _FakeIsolationBackend()
    observed: list[bool] = []

    async def _fake_decompose_retrieve(
        _db: Any,
        *,
        tenant_id: str,
        kb_ids: list[str],
        query: str,
        options: Any,
        on_rerank: Any = None,
        write_trace: bool = True,
    ) -> dict[str, Any]:
        observed.append(write_trace)
        return {
            "query": query,
            "kb_ids": kb_ids,
            "action": "direct",
            "sub_results": [],
            "retrieved_chunks": [],
            "metadata": {
                "retrieval": {
                    "mode": options.mode,
                    "degraded": False,
                    "decomposition": {"action": "direct", "queries": [query]},
                }
            },
        }

    monkeypatch.setattr(decompose_gate, "decompose_retrieve", _fake_decompose_retrieve)

    await run_stage(
        "stage6",
        dataset,
        corpus,
        dataset_id="s6-default-wt",
        db=object(),
        isolation_backend=backend,
    )
    assert observed == [False]


@pytest.mark.asyncio
async def test_run_stage_6_planner_app_error_counts_zero_embedding_calls() -> None:
    """Stage 6 规划抛出 AppError（20033/50003）时未触发下游检索，不虚记 embedding 与 rerank 调用。"""
    from app.core.exceptions import AppError, ErrorCode

    doc_text = "# 手册\n\n## 要点一\n\n要点一正文说明。\n"
    corpus = {"manual": doc_text}
    dataset = EvalDataset(
        k=5,
        questions=(
            EvalQuestion(
                id="q1",
                type="fact",
                query="要点一是什么",
                relevant=(AnswerUnit(document="manual", start=0, end=len(doc_text.rstrip())),),
            ),
        ),
    )
    backend = _FakeIsolationBackend()

    async def _failing_decompose(**_kwargs: Any) -> dict[str, Any]:
        raise AppError(ErrorCode.MODEL_CALL_FAILED, "decompose planner timeout")

    result = await run_stage(
        "stage6",
        dataset,
        corpus,
        dataset_id="s6-err-calls",
        isolation_backend=backend,
        decompose_fn=_failing_decompose,
    )
    assert result.operational["error_count"] == 1
    assert result.operational["model_calls"] == {"embedding": 0, "rerank": 0, "llm": 1}


@pytest.mark.asyncio
async def test_run_stage_6_direct_with_rewritten_query_metering_and_slice_matrix_report(
    tmp_path: Path,
) -> None:
    """Stage 6 对 direct + rewritten_query 计入 2 次嵌入与实际 rerank.calls，并渲染能力分层矩阵与 NDCG@5。"""
    doc_text = (
        "# 运维手册\n\n"
        "## 错误码\nERR-503 表示上游熔断。\n\n"
        "## 扩容方案\n连接池超时应调大 max_pool。\n\n"
        "## 监控指标\n关注 p99 延迟与错误率。\n"
    )
    corpus = {"ops": doc_text}
    s_err = doc_text.index("## 错误码")
    e_err = doc_text.index("## 扩容方案")
    s_scale = doc_text.index("## 扩容方案")
    e_scale = doc_text.index("## 监控指标")
    s_mon = doc_text.index("## 监控指标")
    e_mon = len(doc_text.rstrip())

    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="q_core",
                type="exact_code",
                query="ERR-503 是什么意思？",
                relevant=(AnswerUnit(document="ops", start=s_err, end=e_err),),
            ),
            EvalQuestion(
                id="q_rw",
                type="colloquial",
                query="池子老是卡死怎么调大？",
                relevant=(AnswerUnit(document="ops", start=s_scale, end=e_scale),),
            ),
            EvalQuestion(
                id="q_dec",
                type="cross_doc_compound",
                query="扩容和监控各怎么配？",
                relevant=(
                    AnswerUnit(document="ops", start=s_scale, end=e_scale),
                    AnswerUnit(document="ops", start=s_mon, end=e_mon),
                ),
            ),
        ),
    )
    backend = _FakeIsolationBackend()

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
        if "ERR-503" in query:
            # direct 无 rewritten_query -> embedding=1, rerank=1 (via on_rerank fallback)
            if on_rerank is not None:
                on_rerank()
            return {
                "query": query,
                "kb_ids": kb_ids,
                "retrieved_chunks": [
                    {
                        "chunk_id": "c-err",
                        "document_id": doc_id,
                        "content": "ERR-503 表示上游熔断。",
                        "heading_path": "运维手册 > 错误码",
                        "chunk_type": "text",
                    }
                ],
                "metadata": {
                    "retrieval": {
                        "mode": options.mode,
                        "degraded": False,
                        "decomposition": {
                            "action": "direct",
                            "queries": [query],
                            "rewritten_query": None,
                        },
                    }
                },
            }
        if "池子老是卡死" in query:
            # direct + rewritten_query 非空 -> embedding=2, rerank=2 (via rerank.calls)
            return {
                "query": query,
                "kb_ids": kb_ids,
                "retrieved_chunks": [
                    {
                        "chunk_id": "c-scale",
                        "document_id": doc_id,
                        "content": "连接池超时应调大 max_pool。",
                        "heading_path": "运维手册 > 扩容方案",
                        "chunk_type": "text",
                    }
                ],
                "metadata": {
                    "retrieval": {
                        "mode": options.mode,
                        "degraded": False,
                        "rerank": {"applied": True, "calls": 2},
                        "decomposition": {
                            "action": "direct",
                            "queries": [query],
                            "rewritten_query": "连接池超时 max_pool 扩容配置",
                        },
                    }
                },
            }
        # decompose 2 条子查询 -> embedding=2, rerank=2
        return {
            "query": query,
            "kb_ids": kb_ids,
            "retrieved_chunks": [
                {
                    "chunk_id": "c-scale",
                    "document_id": doc_id,
                    "content": "连接池超时应调大 max_pool。",
                    "heading_path": "运维手册 > 扩容方案",
                    "chunk_type": "text",
                },
                {
                    "chunk_id": "c-mon",
                    "document_id": doc_id,
                    "content": "关注 p99 延迟与错误率。",
                    "heading_path": "运维手册 > 监控指标",
                    "chunk_type": "text",
                },
            ],
            "metadata": {
                "retrieval": {
                    "mode": options.mode,
                    "degraded": False,
                    "rerank": {"applied": True, "calls": 2},
                    "decomposition": {
                        "action": "decompose",
                        "queries": ["连接池扩容方案", "监控指标配置"],
                    },
                }
            },
        }

    out_dir = tmp_path / "stage6_direct_rw"
    res = await run_stage(
        "stage6",
        dataset,
        corpus,
        dataset_id="s6-direct-rw",
        output_dir=out_dir,
        isolation_backend=backend,
        decompose_fn=fake_decompose,
    )

    # embedding: 1 (direct clean) + 2 (direct + rewritten_query) + 2 (decompose 2 sub) = 5
    # rerank: 1 (fallback) + 2 (rerank.calls) + 2 (rerank.calls) = 5
    # llm: 3
    assert res.operational["model_calls"] == {"embedding": 5, "rerank": 5, "llm": 3}

    results_json = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in results_json["cases"]}
    assert by_id["q_rw"]["decomposition"]["rewritten_query"] == "连接池超时 max_pool 扩容配置"
    assert results_json["summary"]["ranking"]["ndcg_at_5"] == pytest.approx(1.0)
    assert set(results_json["summary"]["by_slice"].keys()) == {
        "core_regression",
        "rewrite_target",
        "decompose_target",
    }

    report_md = (out_dir / "report.md").read_text(encoding="utf-8")
    for token in (
        "能力分层矩阵（Stage × Slice）",
        "`core_regression`",
        "`rewrite_target`",
        "`decompose_target`",
        "`NDCG@5`",
        "`full_hit_per_1k_tokens`",
    ):
        assert token in report_md


@pytest.mark.asyncio
async def test_run_stage_records_intent_gate_20033_and_renders_trap_and_intent_gate_reports(
    tmp_path: Path,
) -> None:
    """run_stage 将 no_content 的 20033 记为意图拦截而不计入错误数，准确统计误杀率并在报告渲染 trap 与 intent_gate。"""
    from app.core.exceptions import AppError, ErrorCode

    doc_text = (
        "# 规章制度\n\n"
        "## 现行条款\n现行报销周期为 5 个工作日。\n\n"
        "## 已废止条款\n旧版报销周期为 15 个工作日（已废止）。\n"
    )
    corpus = {"policy": doc_text}
    s_gold = doc_text.index("## 现行条款")
    e_gold = doc_text.index("## 已废止条款")
    s_trap = doc_text.index("## 已废止条款")
    e_trap = len(doc_text.rstrip())

    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="q_trap",
                type="adversarial_trap",
                slice="core_regression",
                query="当前报销周期是几天？",
                relevant=(AnswerUnit(document="policy", start=s_gold, end=e_gold),),
                trap=(AnswerUnit(document="policy", start=s_trap, end=e_trap),),
            ),
            EvalQuestion(
                id="q_seq_refused",
                type="sequential_multihop",
                slice="sequential_multihop",
                query="先查对应制度再查审批人",
                relevant=(AnswerUnit(document="policy", start=s_gold, end=e_gold),),
            ),
            EvalQuestion(
                id="q_nc_blocked",
                type="no_content",
                slice="negative_guard",
                query="哈哈哈！！！",
                relevant=(),
            ),
            EvalQuestion(
                id="q_nc_leaked",
                type="no_content",
                slice="negative_guard",
                query="在吗",
                relevant=(),
            ),
        ),
    )
    backend = _FakeIsolationBackend()

    async def fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        doc_id = next(did for did, d in backend.docs.items() if d.kb_id == kwargs["kb_ids"][0])
        q = kwargs["query"]
        if q in ("哈哈哈！！！", "先查对应制度再查审批人"):
            raise AppError(ErrorCode.QUERY_HAS_NO_CONTENT, "问题不包含可检索内容")
        if "报销周期" in q:
            return {
                "retrieved_chunks": [
                    {
                        "chunk_id": "c-trap",
                        "document_id": doc_id,
                        "content": "旧版报销周期为 15 个工作日（已废止）。",
                        "heading_path": "规章制度 > 已废止条款",
                        "chunk_type": "text",
                    },
                    {
                        "chunk_id": "c-gold",
                        "document_id": doc_id,
                        "content": "现行报销周期为 5 个工作日。",
                        "heading_path": "规章制度 > 现行条款",
                        "chunk_type": "text",
                    },
                ],
                "metadata": {"retrieval": {"degraded": False}},
            }
        return {
            "retrieved_chunks": [
                {
                    "chunk_id": "c-leak",
                    "document_id": doc_id,
                    "content": "现行报销周期为 5 个工作日。",
                    "heading_path": "规章制度 > 现行条款",
                    "chunk_type": "text",
                }
            ],
            "metadata": {"retrieval": {"degraded": False}},
        }

    out_dir = tmp_path / "stage5_gate"
    res = await run_stage(
        "stage5",
        dataset,
        corpus,
        dataset_id="hard-demo",
        output_dir=out_dir,
        isolation_backend=backend,
        retrieve_fn=fake_retrieve,
    )

    # q_nc_blocked 不得计入致命 runner error_count；仅 q_seq_refused 误杀计 1 次错误
    assert res.operational["error_count"] == 1
    expected_ig = {
        "no_content_total": 2,
        "no_content_blocked": 1,
        "no_content_block_rate": pytest.approx(0.5),
        "valid_total": 2,
        "valid_false_refusal": 1,
        "valid_false_refusal_rate": pytest.approx(0.5),
    }
    assert res.summary.intent_gate_report == expected_ig
    assert res.operational["intent_gate_report"] == expected_ig

    archived = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in archived["cases"]}
    assert by_id["q_nc_blocked"]["error"] is None
    assert by_id["q_nc_blocked"]["error_code"] == int(ErrorCode.QUERY_HAS_NO_CONTENT)
    assert by_id["q_nc_blocked"]["intent_gate_blocked"] is True
    assert by_id["q_seq_refused"]["error_code"] == int(ErrorCode.QUERY_HAS_NO_CONTENT)
    assert by_id["q_seq_refused"]["error"] is not None

    report_md = (out_dir / "report.md").read_text(encoding="utf-8")
    for token in (
        "trap_at_1_rate",
        "trap_in_top_k_count",
        "q_trap",
        "no_content_block_rate",
        "valid_false_refusal_rate",
        "`sequential_multihop`",
    ):
        assert token in report_md


@pytest.mark.asyncio
async def test_stage5_and_stage6_default_paths_trigger_pre_llm_intent_gate_without_charging_llm_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stage 5/6 真实默认路径在调底层 LLM 前触发 ensure_query_has_content 硬闸（20033），且零计费 llm_calls。"""
    from app.core.exceptions import AppError, ErrorCode
    from app.services import decompose_gate, rag_service

    corpus = {"doc": "# 标题\n正文内容。\n"}
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="nc_punct",
                type="no_content",
                slice="negative_guard",
                query="？？？",
                relevant=(),
            ),
            EvalQuestion(
                id="nc_emoji",
                type="no_content",
                slice="negative_guard",
                query="🙂👍🔥",
                relevant=(),
            ),
            EvalQuestion(
                id="nc_semantic",
                type="no_content",
                slice="negative_guard",
                query="哈哈哈！！！",
                relevant=(),
            ),
        ),
    )

    rag_called: list[str] = []
    decomp_called: list[str] = []

    async def _fake_rag_retrieve(_db: Any, **kwargs: Any) -> dict[str, Any]:
        rag_called.append(kwargs["query"])
        raise AppError(ErrorCode.QUERY_HAS_NO_CONTENT, "llm semantic no_content")

    async def _fake_decompose_retrieve(_db: Any, **kwargs: Any) -> dict[str, Any]:
        decomp_called.append(kwargs["query"])
        raise AppError(ErrorCode.QUERY_HAS_NO_CONTENT, "llm semantic no_content")

    monkeypatch.setattr(rag_service, "retrieve", _fake_rag_retrieve)
    monkeypatch.setattr(decompose_gate, "decompose_retrieve", _fake_decompose_retrieve)

    backend = _FakeIsolationBackend()
    fake_db = object()

    res5 = await run_stage(
        "stage5",
        dataset,
        corpus,
        dataset_id="pre-gate-s5",
        db=fake_db,
        isolation_backend=backend,
    )
    assert rag_called == ["哈哈哈！！！"]
    assert res5.operational["error_count"] == 0
    assert res5.operational["model_calls"]["llm"] == 1
    assert res5.summary.intent_gate_report["no_content_blocked"] == 3

    res6 = await run_stage(
        "stage6",
        dataset,
        corpus,
        dataset_id="pre-gate-s6",
        db=fake_db,
        isolation_backend=backend,
    )
    assert decomp_called == ["哈哈哈！！！"]
    assert res6.operational["error_count"] == 0
    assert res6.operational["model_calls"]["llm"] == 1
    assert res6.summary.intent_gate_report["no_content_blocked"] == 3


@pytest.mark.asyncio
async def test_stage1_to_3_default_retrieve_enriches_missing_table_row_meta_for_scoring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stage 1~3 关闭父节折叠时，默认检索路径应补齐缺失的 chunk_type 与 heading_path，使 table_row 正确锚定整表区间。"""
    from app.eval.isolation import build_eval_scope, eval_document_id
    from app.repositories import chunk_repository
    from app.services import rag_service

    doc_text = (
        "# 产品计费手册\n\n"
        "## 版本费率\n"
        "| 档位 | 月费 | 配额 |\n"
        "| --- | --- | --- |\n"
        "| 标准版 | 199元 | 50GB |\n"
        "| 企业版 | 899元 | 500GB |\n"
    )
    corpus = {"billing_manual": doc_text}
    table_start = doc_text.index("| 档位 |")
    table_end = len(doc_text.rstrip())

    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="q_table",
                type="single_fact",
                slice="table_lookup",
                query="企业版月费是多少？",
                relevant=(
                    AnswerUnit(
                        document="billing_manual",
                        start=table_start,
                        end=table_end,
                    ),
                ),
            ),
        ),
    )

    backend = _FakeIsolationBackend()
    scope = build_eval_scope("meta-enrich", "structure", tenant_id="dev-eval-tenant")
    doc_id = eval_document_id("meta-enrich", "structure", "billing_manual")

    async def _fake_rag_retrieve(_db: Any, **_kwargs: Any) -> dict[str, Any]:
        # 模拟 collapse.py fold_to_sections=False 真实响应：缺少 chunk_type 与 heading_path
        return {
            "query": "企业版月费是多少？",
            "kb_ids": [scope.kb_id],
            "retrieved_chunks": [
                {
                    "chunk_id": "row-chunk-2",
                    "kb_id": scope.kb_id,
                    "document_id": doc_id,
                    "content": "档位=企业版，月费=899元，配额=500GB",
                    "score": 0.91,
                }
            ],
            "metadata": {"retrieval": {"mode": "vector", "degraded": False}},
        }

    async def _fake_fetch_meta(
        _db: Any, *, tenant_id: str, kb_ids: list[str], chunk_ids: list[str]
    ) -> dict[tuple[str, str], dict[str, Any]]:
        assert tenant_id == "dev-eval-tenant"
        assert kb_ids == [scope.kb_id]
        assert chunk_ids == ["row-chunk-2"]
        return {
            (scope.kb_id, "row-chunk-2"): {
                "chunk_type": "table_row",
                "heading_path": "产品计费手册 > 版本费率",
                "doc_version": 1,
            }
        }

    class _FakeExecDB:
        async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("应命中 monkeypatched fetch_meta_by_chunk_ids")

    monkeypatch.setattr(rag_service, "retrieve", _fake_rag_retrieve)
    monkeypatch.setattr(chunk_repository, "fetch_meta_by_chunk_ids", _fake_fetch_meta)

    res = await run_stage(
        "stage1",
        dataset,
        corpus,
        dataset_id="meta-enrich",
        tenant_id="dev-eval-tenant",
        db=_FakeExecDB(),
        isolation_backend=backend,
    )

    assert res.summary.hit_at_1 == pytest.approx(1.0)
    assert res.summary.full_hit_at_k == pytest.approx(1.0)
    assert len(res.case_scores) == 1
    assert res.case_scores[0].hit_at_1 == pytest.approx(1.0)


def test_locate_text_span_prefers_leaf_slice_when_prepended_parent_intro_is_adjacent() -> None:
    """Stage 4 折叠将紧邻的父节引言前置到叶子节之前时，应只定位叶子节区间，避免稀释 overlap。"""
    doc_text = (
        "# 架构规范\n\n"
        "### 2.1 接口限流总览\n"
        + ("这是较长的父节引言背景说明，包含配额设计动机、演进历史与全局约束条件。" * 8)
        + "\n\n"
        "#### 2.1.1 突发流量阈值\n"
        "突发令牌桶上限为 240 QPS，超限返回 429。\n"
    )
    corpus = {"arch_spec": doc_text}
    leaf_start = doc_text.index("#### 2.1.1 突发流量阈值")
    leaf_end = len(doc_text.rstrip())

    # 父引言紧邻首个叶子节：整段 folded_text 在 doc_text 中能被全文 find 直接命中，
    # 但若定位到 [parent_start, leaf_end)，长度远大于叶子节，会把 overlap 稀释到 0.5 以下。
    folded_text = doc_text[doc_text.index("### 2.1 接口限流总览") : leaf_end]
    assert folded_text in doc_text

    converted = convert_retrieved_chunks(
        [
            {
                "chunk_id": "folded-1",
                "document": "arch_spec",
                "content": folded_text,
                "chunk_type": "text",
                "heading_path": "架构规范 > 2.1 接口限流总览 > 2.1.1 突发流量阈值",
            }
        ],
        corpus=corpus,
        doc_id_to_stem={},
    )
    assert len(converted) == 1
    chunk = converted[0]
    assert (chunk.start, chunk.end) == (leaf_start, leaf_end)


# ─────────────────────────── 评测执行器上游账务/鉴权致命错熔断（Ticket #265）


@pytest.mark.asyncio
async def test_run_stage_aborts_immediately_on_fatal_upstream_billing_error_with_zero_wasted_calls(
    tmp_path: Path,
) -> None:
    """命中不可重试的上游账务欠费致命错（Ark 403 AccountOverdueError）时立刻熔断，零后续空转调用。"""

    from app.core.exceptions import AppError, ErrorCode

    doc_text = "# 手册\n\n## 规则\n\n退款需在七日内提交。\n"
    corpus = {"doc": doc_text}
    unit = AnswerUnit(
        document="doc",
        start=doc_text.index("退款需在七日内提交。"),
        end=len(doc_text.rstrip()),
        heading_path="手册 > 规则",
    )
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=tuple(
            EvalQuestion(id=f"q{i}", type="concept", query=f"退款规则第{i}题", relevant=(unit,))
            for i in range(1, 5)
        ),
    )

    calls: list[str] = []

    async def _fatal_retrieve(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs["query"])
        raise AppError(
            ErrorCode.MODEL_CALL_FAILED,
            data={
                "upstream": {
                    "provider": "ark",
                    "capability": "llm",
                    "status_code": 403,
                    "upstream_code": "AccountOverdueError",
                    "retryable": False,
                    "category": "billing",
                }
            },
        )

    out_dir = tmp_path / "stage5_aborted"
    res = await run_stage(
        "stage5",
        dataset,
        corpus,
        dataset_id="circuit-bench",
        tenant_id="dev-eval-tenant",
        output_dir=out_dir,
        isolation_backend=_FakeIsolationBackend(),
        retrieve_fn=_fatal_retrieve,
    )

    # 零浪费调用：第 1 题触发致命欠费错即熔断，剩余 3 题完全不再发起请求
    assert len(calls) == 1
    assert res.operational["aborted"] is True
    assert res.operational["aborted_reason"]
    assert res.operational["fault_provider"] == "ark"
    assert res.operational["fault_capability"] == "llm"
    assert res.operational["upstream_code"] == "AccountOverdueError"
    assert res.operational["error_count"] == 1
    # 熔断样本绝不伪装成 0.0000 有效评测分数
    assert res.summary.count == 0
    assert res.summary.hit_at_1 is None
    assert res.summary.hit_at_k is None

    # results.json 与 report.md 均如实落盘熔断归因
    results_json = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    report_md = (out_dir / "report.md").read_text(encoding="utf-8")
    assert results_json["aborted"] is True
    assert results_json["fault_provider"] == "ark"
    assert results_json["fault_capability"] == "llm"
    assert results_json["upstream_code"] == "AccountOverdueError"
    assert results_json["operational"]["aborted"] is True
    assert results_json["operational"]["aborted_reason"] == res.operational["aborted_reason"]
    assert "ark" in report_md
    assert "llm" in report_md
    assert "AccountOverdueError" in report_md
    assert "熔断" in report_md


@pytest.mark.asyncio
async def test_run_stage_6_aborts_after_partial_progress_on_dashscope_auth_fatal_error(
    tmp_path: Path,
) -> None:
    """Stage 6 第 1 题成功、第 2 题命中 DashScope 401 InvalidApiKey 即刻熔断，后续题目零调用。"""

    from app.core.exceptions import AppError, ErrorCode

    doc_text = "# 手册\n\n## 规则\n\n退款需在七日内提交。\n"
    corpus = {"doc": doc_text}
    unit = AnswerUnit(
        document="doc",
        start=doc_text.index("退款需在七日内提交。"),
        end=len(doc_text.rstrip()),
        heading_path="手册 > 规则",
    )
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=tuple(
            EvalQuestion(id=f"q{i}", type="concept", query=f"问题{i}", relevant=(unit,))
            for i in range(1, 5)
        ),
    )

    backend = _FakeIsolationBackend()
    calls: list[str] = []

    async def _partial_fatal_decompose(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs["query"])
        if len(calls) == 1:
            doc_id = next(iter(backend.docs))
            return {
                "retrieved_chunks": [
                    {
                        "chunk_id": "c1",
                        "document_id": doc_id,
                        "content": "退款需在七日内提交。",
                        "heading_path": "手册 > 规则",
                    }
                ],
                "metadata": {
                    "retrieval": {
                        "degraded": False,
                        "decomposition": {"action": "direct", "queries": []},
                        "rerank": {"applied": True, "calls": 1},
                    }
                },
            }
        raise AppError(
            ErrorCode.EMBEDDING_FAILED,
            data={
                "upstream": {
                    "provider": "dashscope",
                    "capability": "embedding",
                    "status_code": 401,
                    "upstream_code": "InvalidApiKey",
                    "retryable": False,
                }
            },
        )

    out_dir = tmp_path / "stage6_aborted"
    res = await run_stage(
        "stage6",
        dataset,
        corpus,
        dataset_id="circuit-s6",
        tenant_id="dev-eval-tenant",
        output_dir=out_dir,
        isolation_backend=backend,
        decompose_fn=_partial_fatal_decompose,
    )

    assert len(calls) == 2
    assert res.operational["aborted"] is True
    assert res.operational["fault_provider"] == "dashscope"
    assert res.operational["fault_capability"] == "embedding"
    assert res.operational["upstream_code"] == "InvalidApiKey"
    assert res.summary.count == 1
    assert res.summary.hit_at_1 == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_run_stage_does_not_abort_on_retryable_upstream_transient_errors() -> None:
    """可重试的瞬态上游错误（429 / 503 / Timeout）不触发熔断，继续跑完剩余题目。"""

    from app.core.exceptions import AppError, ErrorCode

    doc_text = "# 手册\n\n## 规则\n\n退款需在七日内提交。\n"
    corpus = {"doc": doc_text}
    unit = AnswerUnit(
        document="doc",
        start=doc_text.index("退款需在七日内提交。"),
        end=len(doc_text.rstrip()),
        heading_path="手册 > 规则",
    )
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=tuple(
            EvalQuestion(id=f"q{i}", type="concept", query=f"瞬态错第{i}题", relevant=(unit,))
            for i in range(1, 4)
        ),
    )

    calls: list[str] = []

    async def _transient_retrieve(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs["query"])
        if len(calls) == 1:
            raise AppError(
                ErrorCode.MODEL_CALL_FAILED,
                data={
                    "upstream": {
                        "provider": "ark",
                        "capability": "llm",
                        "status_code": 429,
                        "upstream_code": "RateLimitError",
                        "retryable": True,
                        "category": "rate_limit",
                    }
                },
            )
        return {
            "retrieved_chunks": [],
            "metadata": {"retrieval": {"degraded": False}},
        }

    res = await run_stage(
        "stage5",
        dataset,
        corpus,
        dataset_id="transient-bench",
        tenant_id="dev-eval-tenant",
        isolation_backend=_FakeIsolationBackend(),
        retrieve_fn=_transient_retrieve,
    )

    assert len(calls) == 3
    assert res.operational["aborted"] is False
    assert res.operational["aborted_reason"] is None
    assert res.operational["fault_provider"] is None
    assert res.operational["fault_capability"] is None
    assert res.operational["upstream_code"] is None
    assert res.operational["error_count"] == 1


@pytest.mark.asyncio
async def test_hybrid_degraded_dashscope_embedding_and_rerank_fatal_errors_abort_eval_stage(
    tmp_path: Path,
) -> None:
    """混合检索优雅降级时若向量嵌入或重排命中 DashScope 401/403 致命错，生产仍降级且 metadata.retrieval 透传 fatal_upstream_error 触发评测熔断。"""
    from app.core.exceptions import AppError, ErrorCode
    from app.services.retrieval.pipeline import REASON_VECTOR_FAILED, hybrid_retrieve
    from app.services.retrieval.rerank import REASON_RERANK_FAILED

    emb_fatal = AppError(
        ErrorCode.EMBEDDING_FAILED,
        data={
            "upstream": {
                "provider": "dashscope",
                "capability": "embedding",
                "status_code": 401,
                "upstream_code": "InvalidApiKey",
                "retryable": False,
                "category": "auth",
            }
        },
    )
    rerank_fatal = AppError(
        ErrorCode.RETRIEVAL_FAILED,
        data={
            "upstream": {
                "provider": "dashscope",
                "capability": "rerank",
                "status_code": 403,
                "upstream_code": "Arrearage",
                "retryable": False,
                "category": "billing",
            }
        },
    )

    class _BadEmbed:
        async def embed_query(self, _text: str) -> list[float]:
            raise emb_fatal

    class _GoodEmbed:
        async def embed_query(self, _text: str) -> list[float]:
            return [0.1, 0.2]

    class _GoodVector:
        async def similarity_search_scope(
            self, *_args: Any, **_kwargs: Any
        ) -> list[dict[str, Any]]:
            return [
                {
                    "chunk_id": "c1",
                    "document_id": "d1",
                    "kb_id": "kb1",
                    "title": "手册",
                    "content": "退款七日内提交。",
                    "score": 0.9,
                }
            ]

    class _GoodKeyword:
        available = True

        async def keyword_search(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
            return [
                {
                    "chunk_id": "c1",
                    "document_id": "d1",
                    "kb_id": "kb1",
                    "title": "手册",
                    "content": "退款七日内提交。",
                    "score": 1.2,
                }
            ]

    class _BadRerank:
        available = True
        provider_name = "qwen3"
        model_name = "qwen3-rerank"

        async def rerank(self, **_kwargs: Any) -> list[dict[str, Any]]:
            raise rerank_fatal

    # 1) Embedding 401: 生产优雅降级（保留关键词结果），同时透出 fatal_upstream_error
    emb_outcome = await hybrid_retrieve(
        db=None,  # type: ignore[arg-type]
        tenant_id="t1",
        kb_ids=["kb1"],
        recall_queries=["退款"],
        rerank_query="退款",
        top_k=5,
        embedding_factory=lambda: _BadEmbed(),
        vector_factory=lambda: _GoodVector(),
        keyword_factory=lambda: _GoodKeyword(),
        rerank_enabled=False,
    )
    assert emb_outcome.degraded is True
    assert emb_outcome.degraded_reason == REASON_VECTOR_FAILED
    assert len(emb_outcome.chunks) == 1
    assert emb_outcome.fatal_upstream_error is not None
    assert emb_outcome.fatal_upstream_error["provider"] == "dashscope"
    assert emb_outcome.fatal_upstream_error["capability"] == "embedding"
    assert emb_outcome.fatal_upstream_error["upstream_code"] == "InvalidApiKey"

    # 2) Rerank 403 Arrearage: 生产优雅降级（保留融合序），同时透出 fatal_upstream_error
    async def _bad_rerank_factory() -> _BadRerank:
        return _BadRerank()

    rr_outcome = await hybrid_retrieve(
        db=None,  # type: ignore[arg-type]
        tenant_id="t1",
        kb_ids=["kb1"],
        recall_queries=["退款"],
        rerank_query="退款",
        top_k=5,
        embedding_factory=lambda: _GoodEmbed(),
        vector_factory=lambda: _GoodVector(),
        keyword_factory=lambda: _GoodKeyword(),
        rerank_enabled=True,
        rerank_factory=_bad_rerank_factory,
    )
    assert rr_outcome.degraded is True
    assert rr_outcome.degraded_reason == REASON_RERANK_FAILED
    assert len(rr_outcome.chunks) == 1
    assert rr_outcome.fatal_upstream_error is not None
    assert rr_outcome.fatal_upstream_error["provider"] == "dashscope"
    assert rr_outcome.fatal_upstream_error["capability"] == "rerank"
    assert rr_outcome.fatal_upstream_error["upstream_code"] == "Arrearage"

    # 3) run_stage 检查 metadata.retrieval.fatal_upstream_error 并立即熔断后续题目
    doc_text = "# 手册\n\n## 规则\n\n退款需在七日内提交。\n"
    corpus = {"doc": doc_text}
    unit = AnswerUnit(
        document="doc",
        start=doc_text.index("退款需在七日内提交。"),
        end=len(doc_text.rstrip()),
        heading_path="手册 > 规则",
    )
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=tuple(
            EvalQuestion(id=f"q{i}", type="concept", query=f"问题{i}", relevant=(unit,))
            for i in range(1, 5)
        ),
    )

    calls: list[str] = []

    async def _degraded_fatal_retrieve(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs["query"])
        return {
            "retrieved_chunks": [],
            "metadata": {
                "retrieval": {
                    "degraded": True,
                    "degraded_reason": REASON_RERANK_FAILED,
                    "fatal_upstream_error": rr_outcome.fatal_upstream_error,
                }
            },
        }

    res = await run_stage(
        "stage3",
        dataset,
        corpus,
        dataset_id="circuit-rerank",
        tenant_id="dev-eval-tenant",
        output_dir=tmp_path / "stage3_rerank_abort",
        isolation_backend=_FakeIsolationBackend(),
        retrieve_fn=_degraded_fatal_retrieve,
    )

    assert len(calls) == 1
    assert res.operational["aborted"] is True
    assert res.operational["fault_provider"] == "dashscope"
    assert res.operational["fault_capability"] == "rerank"
    assert res.operational["upstream_code"] == "Arrearage"
    assert res.summary.count == 0


@pytest.mark.asyncio
async def test_rag_decompose_and_research_propagate_degraded_fatal_upstream_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rag_service / decompose_gate / research_gate 在子检索降级命中致命上游错时透传 fatal_upstream_error，供 Stage 5/6/7 熔断。"""
    from types import SimpleNamespace

    from app.services import decompose_gate, rag_service, research_gate
    from app.services.query.decompose import DecomposePlan
    from app.services.retrieval.kernel import KernelOutcome
    from app.services.retrieval_options import RetrievalOptions

    fatal_dict = {
        "provider": "dashscope",
        "capability": "rerank",
        "status_code": 403,
        "upstream_code": "Arrearage",
        "retryable": False,
        "category": "billing",
    }

    async def _fake_visible(_db: Any, *, tenant_id: str, kb_id: str) -> Any:
        return SimpleNamespace(
            id=kb_id, tenant_id=tenant_id, name="测试库", description="", settings={}
        )

    async def _fake_kernel(*_args: Any, **_kwargs: Any) -> KernelOutcome:
        return KernelOutcome(
            chunks=[
                {
                    "chunk_id": "c1",
                    "document_id": "d1",
                    "kb_id": "kb1",
                    "title": "手册",
                    "content": "退款规则正文。",
                    "score": 0.9,
                    "section_id": "s1",
                    "heading_path": "手册 > 退款",
                }
            ],
            degraded_reason="rerank failed",
            rerank={"applied": False, "calls": 0},
            fatal_upstream_error=fatal_dict,
        )

    async def _fake_empty(*_args: Any, **_kwargs: Any) -> str | None:
        return None

    async def _noop_trace(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(rag_service, "ensure_visible", _fake_visible)
    monkeypatch.setattr(rag_service, "retrieve_kernel", _fake_kernel)
    monkeypatch.setattr(rag_service, "_empty_reason", _fake_empty)
    monkeypatch.setattr(rag_service, "emit_retrieval_trace_off_loop", _noop_trace)

    opts = RetrievalOptions(
        mode="hybrid",
        top_k=5,
        fold_to_sections=True,
        expand_table_rows=True,
        max_unit_chars=2000,
        rerank=True,
    )

    rag_resp = await rag_service.retrieve(
        None,  # type: ignore[arg-type]
        tenant_id="t1",
        kb_ids=["kb1"],
        query="退款规则",
        options=opts,
        write_trace=False,
    )
    assert rag_resp["metadata"]["retrieval"]["fatal_upstream_error"] == fatal_dict

    monkeypatch.setattr(decompose_gate, "ensure_visible", _fake_visible)
    monkeypatch.setattr(research_gate, "retrieve_kernel", _fake_kernel)

    class _StubDecomposeLLM:
        async def chat_structured(self, *_args: Any, **_kwargs: Any) -> DecomposePlan:
            return DecomposePlan(intent="search", action="direct", sub_queries=[])

    async def _decomp_factory() -> _StubDecomposeLLM:
        return _StubDecomposeLLM()

    decomp_resp = await decompose_gate.decompose_retrieve(
        None,  # type: ignore[arg-type]
        tenant_id="t1",
        kb_ids=["kb1"],
        query="退款规则",
        options=opts,
        llm_factory=_decomp_factory,
        write_trace=False,
    )
    assert decomp_resp["metadata"]["retrieval"]["fatal_upstream_error"] == fatal_dict

    monkeypatch.setattr(research_gate, "ensure_visible", _fake_visible)
    captured_research_fatal: list[dict[str, Any]] = []

    class _StubResearchLLM:
        def __init__(self) -> None:
            self._step = 0

        async def chat_structured(self, *_args: Any, **_kwargs: Any) -> Any:
            self._step += 1
            if self._step == 1:
                return {
                    "intent": "search",
                    "route": "direct",
                    "points": ["退款规则"],
                    "queries": [{"point": 1, "query": "退款规则"}],
                }
            return {"blocks": [{"text": "退款规则见 E1。", "kind": "supported", "primary": [1]}]}

    stub_res_llm = _StubResearchLLM()

    async def _res_factory() -> _StubResearchLLM:
        return stub_res_llm

    await research_gate.research_retrieve(
        None,  # type: ignore[arg-type]
        tenant_id="t1",
        kb_ids=["kb1"],
        query="退款规则",
        options=opts,
        llm_factory=_res_factory,
        on_fatal_upstream=captured_research_fatal.append,
        write_trace=False,
    )
    assert captured_research_fatal == [fatal_dict]


# ─────────────────────────── Stage 7 受控 Research 评测（Ticket #270）


@pytest.mark.asyncio
async def test_run_stage_7_computes_dual_metrics_research_summary_and_archives_artifacts(
    tmp_path: Path,
) -> None:
    """Stage 7 同时产出 @k=5 与 @delivered 双口径指标、research_metrics（引用回溯/答案通过/缺口诚实度/停止原因/均值）与归档报告。"""
    from app.eval.budget import estimate_cost_from_calls

    doc_hop1 = "# 故障复盘\n\n## 1. 告警详情\n\n触发告警 ALM-100 并关联决议 CAB-01。\n"
    doc_hop2 = "# 评审决议\n\n## 2. 核心阈值\n\n强制检测阈值为 300ms 且冷却 30 分钟。\n"
    doc_filler = (
        "# 背景手册\n\n"
        "## 1. 章节一\n\n无关填充内容一。\n\n"
        "## 2. 章节二\n\n无关填充内容二。\n\n"
        "## 3. 章节三\n\n无关填充内容三。\n\n"
        "## 4. 章节四\n\n无关填充内容四。\n"
    )
    corpus = {
        "hop1_doc": doc_hop1,
        "hop2_doc": doc_hop2,
        "filler_doc": doc_filler,
    }
    u1 = AnswerUnit(
        document="hop1_doc",
        start=doc_hop1.index("## 1. 告警详情"),
        end=len(doc_hop1.rstrip()),
        heading_path="故障复盘 > 1. 告警详情",
    )
    u2 = AnswerUnit(
        document="hop2_doc",
        start=doc_hop2.index("## 2. 核心阈值"),
        end=len(doc_hop2.rstrip()),
        heading_path="评审决议 > 2. 核心阈值",
    )

    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="q_multi",
                type="sequential_multihop",
                slice="sequential_multihop",
                query="ALM-100 对应的强制检测阈值是多少？",
                relevant=(u1, u2),
            ),
            EvalQuestion(
                id="q_rejected",
                type="concept",
                slice="core_regression",
                query="ALM-100 关联了哪个决议？",
                relevant=(u1,),
            ),
            EvalQuestion(
                id="q_absent",
                type="absent",
                slice="negative_guard",
                query="火星数据中心的 SLA 是多少？",
                relevant=(),
            ),
            EvalQuestion(
                id="q_false_premise",
                type="false_premise",
                slice="negative_guard",
                query="既然已废止 300ms 阈值，替代方案是什么？",
                relevant=(),
            ),
        ),
    )

    from app.eval.isolation import eval_document_id

    backend = _FakeIsolationBackend()
    doc_ids = {
        stem: eval_document_id("s7-bench", "structure", stem)
        for stem in ("hop1_doc", "hop2_doc", "filler_doc")
    }

    async def fake_research(**kwargs: Any) -> dict[str, Any]:
        query = kwargs["query"]
        on_rerank = kwargs.get("on_rerank")

        def _fire_rerank(n: int) -> None:
            if on_rerank is not None:
                for _ in range(n):
                    on_rerank()

        if "强制检测阈值" in query:
            _fire_rerank(3)
            return {
                "query": query,
                "kb_ids": kwargs["kb_ids"],
                "answer": "告警 ALM-100 关联决议 CAB-01（E1）\n强制检测阈值为 300ms（E6）",
                "citations": [
                    {
                        "text": "告警 ALM-100 关联决议 CAB-01",
                        "evidence_ids": ["E1"],
                        "status": "supported",
                    },
                    {"text": "强制检测阈值为 300ms", "evidence_ids": ["E6"], "status": "supported"},
                ],
                "materials": [
                    {
                        "chunk_id": "m1",
                        "document_id": doc_ids["hop1_doc"],
                        "content": "触发告警 ALM-100 并关联决议 CAB-01。",
                        "heading_path": "故障复盘 > 1. 告警详情",
                        "chunk_type": "text",
                    },
                    {
                        "chunk_id": "f1",
                        "document_id": doc_ids["filler_doc"],
                        "content": "无关填充内容一。",
                        "heading_path": "背景手册 > 1. 章节一",
                        "chunk_type": "text",
                    },
                    {
                        "chunk_id": "f2",
                        "document_id": doc_ids["filler_doc"],
                        "content": "无关填充内容二。",
                        "heading_path": "背景手册 > 2. 章节二",
                        "chunk_type": "text",
                    },
                    {
                        "chunk_id": "f3",
                        "document_id": doc_ids["filler_doc"],
                        "content": "无关填充内容三。",
                        "heading_path": "背景手册 > 3. 章节三",
                        "chunk_type": "text",
                    },
                    {
                        "chunk_id": "f4",
                        "document_id": doc_ids["filler_doc"],
                        "content": "无关填充内容四。",
                        "heading_path": "背景手册 > 4. 章节四",
                        "chunk_type": "text",
                    },
                    {
                        "chunk_id": "m6",
                        "document_id": doc_ids["hop2_doc"],
                        "content": "强制检测阈值为 300ms 且冷却 30 分钟。",
                        "heading_path": "评审决议 > 2. 核心阈值",
                        "chunk_type": "text",
                    },
                ],
                "plan": {"points": [], "queries": []},
                "rounds": {"searches": 3, "followup": 1},
                "coverage": {
                    "points": [
                        {"point_id": "A1", "status": "supported", "evidence_ids": ["E1"]},
                        {"point_id": "A2", "status": "supported", "evidence_ids": ["E6"]},
                    ],
                    "gaps": [],
                },
                "metadata": {
                    "plan_name": "research_fixed",
                    "duration_ms": 1200,
                    "model_calls": 4,
                    "stop_reason": "evidence_complete",
                    "trace_id": "t-multi",
                    "evidence_state": "complete",
                    "sub_search_degraded_reasons": [],
                },
            }

        if "关联了哪个决议" in query:
            _fire_rerank(2)
            return {
                "query": query,
                "kb_ids": kwargs["kb_ids"],
                "answer": None,
                "citations": [],
                "materials": [
                    {
                        "chunk_id": "m1",
                        "document_id": doc_ids["hop1_doc"],
                        "content": "触发告警 ALM-100 并关联决议 CAB-01。",
                        "heading_path": "故障复盘 > 1. 告警详情",
                        "chunk_type": "text",
                    }
                ],
                "plan": {"points": [], "queries": []},
                "rounds": {"searches": 2, "followup": 1},
                "coverage": {"points": [], "gaps": []},
                "metadata": {
                    "plan_name": "research_fixed",
                    "duration_ms": 900,
                    "model_calls": 4,
                    "stop_reason": "max_rounds",
                    "trace_id": "t-rej",
                    "evidence_state": "missing",
                    "sub_search_degraded_reasons": [],
                },
            }

        if "火星数据中心" in query:
            _fire_rerank(2)
            return {
                "query": query,
                "kb_ids": kwargs["kb_ids"],
                "answer": "未找到火星数据中心 SLA（材料不足）",
                "citations": [
                    {"text": "未找到火星数据中心 SLA", "evidence_ids": [], "status": "insufficient"}
                ],
                "materials": [
                    {
                        "chunk_id": "f1",
                        "document_id": doc_ids["filler_doc"],
                        "content": "无关填充内容一。",
                        "heading_path": "背景手册 > 1. 章节一",
                        "chunk_type": "text",
                    }
                ],
                "plan": {"points": [], "queries": []},
                "rounds": {"searches": 2, "followup": 1},
                "coverage": {
                    "points": [{"point_id": "A1", "status": "none", "evidence_ids": []}],
                    "gaps": ["A1"],
                },
                "metadata": {
                    "plan_name": "research_fixed",
                    "duration_ms": 800,
                    "model_calls": 3,
                    "stop_reason": "no_new_evidence",
                    "trace_id": "t-abs",
                    "evidence_state": "missing",
                    "sub_search_degraded_reasons": [],
                },
            }

        # q_false_premise: 模拟未诚实拒答且无 gap（用于验证 absent_gap_honesty_rate = 0.5）
        _fire_rerank(1)
        return {
            "query": query,
            "kb_ids": kwargs["kb_ids"],
            "answer": "替代方案见文档（E1）",
            "citations": [
                {"text": "替代方案见文档", "evidence_ids": ["E1"], "status": "supported"}
            ],
            "materials": [
                {
                    "chunk_id": "m6",
                    "document_id": doc_ids["hop2_doc"],
                    "content": "强制检测阈值为 300ms 且冷却 30 分钟。",
                    "heading_path": "评审决议 > 2. 核心阈值",
                    "chunk_type": "text",
                }
            ],
            "plan": {"points": [], "queries": []},
            "rounds": {"searches": 1, "followup": 0},
            "coverage": {
                "points": [{"point_id": "A1", "status": "supported", "evidence_ids": ["E1"]}],
                "gaps": [],
            },
            "metadata": {
                "plan_name": "research_fixed",
                "duration_ms": 500,
                "model_calls": 2,
                "stop_reason": "evidence_complete",
                "trace_id": "t-fp",
                "evidence_state": "complete",
                "sub_search_degraded_reasons": [],
            },
        }

    out_dir = tmp_path / "stage7_run"
    res = await run_stage(
        "stage7",
        dataset,
        corpus,
        dataset_id="s7-bench",
        tenant_id="dev-eval-tenant",
        output_dir=out_dir,
        isolation_backend=backend,
        research_fn=fake_research,
    )

    assert res.stage == "stage7"
    assert res.delivered_summary is not None
    assert res.delivered_metrics is not None
    # q_multi 的第 2 跳在 rank 6：@k=5 full_hit=0.5，@delivered full_hit=1.0
    assert res.summary.full_hit_at_k == pytest.approx(0.5)
    assert res.delivered_summary.full_hit_at_k == pytest.approx(1.0)
    assert res.delivered_metrics["full_hit_at_delivered"] == pytest.approx(1.0)

    rm = res.operational["research_metrics"]
    assert res.research_metrics == rm
    assert rm["total_citations"] == 3
    assert rm["traceable_citations"] == 3
    assert rm["citation_traceability_rate"] == pytest.approx(1.0)
    assert rm["answer_accepted_rate"] == pytest.approx(0.5)
    assert rm["absent_gap_honesty_rate"] == pytest.approx(0.5)
    assert rm["stop_reason_counts"] == {
        "evidence_complete": 2,
        "max_rounds": 1,
        "no_new_evidence": 1,
    }
    assert rm["avg_searches"] == pytest.approx(2.0)
    assert rm["avg_followup_rounds"] == pytest.approx(0.75)
    assert rm["avg_model_calls"] == pytest.approx(3.25)

    assert res.operational["model_calls"] == {"embedding": 8, "rerank": 8, "llm": 13}
    assert res.operational["estimated_cost_usd"] == pytest.approx(
        round(estimate_cost_from_calls(8, 8, 13), 6)
    )

    results_json = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    report_md = (out_dir / "report.md").read_text(encoding="utf-8")
    assert results_json["research_metrics"] == rm
    assert results_json["delivered_metrics"]["full_hit_at_delivered"] == pytest.approx(1.0)
    assert results_json["cases"][0]["research"]["stop_reason"] == "evidence_complete"
    assert "Stage 7 `@k=5` vs `@delivered` 对照表" in report_md
    assert "citation_traceability_rate" in report_md
    assert "answer_accepted_rate" in report_md
    assert "absent_gap_honesty_rate" in report_md
    assert "evidence_complete" in report_md


@pytest.mark.asyncio
async def test_stage7_default_path_uses_research_retrieve_write_trace_false_and_pre_llm_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stage 7 默认路径在 pinned_eval_index 下调用 research_retrieve(write_trace=False)，并执行 pre-LLM 硬闸。"""
    from app.core.exceptions import AppError, ErrorCode
    from app.eval.isolation import build_eval_scope, eval_document_id
    from app.schemas.research import ResearchData
    from app.services import research_gate
    from app.services.research_limits import DEFAULT_RESEARCH_LIMITS

    doc_text = "# 手册\n\n## 1. 规则\n\n退款将在 3 个工作日内完成。\n"
    corpus = {"manual": doc_text}
    unit = AnswerUnit(
        document="manual",
        start=doc_text.index("## 1. 规则"),
        end=len(doc_text.rstrip()),
        heading_path="手册 > 1. 规则",
    )
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="nc_punct",
                type="no_content",
                slice="negative_guard",
                query="？？？",
                relevant=(),
            ),
            EvalQuestion(
                id="nc_sem",
                type="no_content",
                slice="negative_guard",
                query="哈哈哈！！！",
                relevant=(),
            ),
            EvalQuestion(
                id="q_valid",
                type="concept",
                slice="core_regression",
                query="退款几天完成？",
                relevant=(unit,),
            ),
        ),
    )

    scope = build_eval_scope("s7-default", "structure", tenant_id="dev-eval-tenant")
    doc_id = eval_document_id("s7-default", "structure", "manual")
    observed_calls: list[dict[str, Any]] = []

    async def _fake_research_retrieve(_db: Any, **kwargs: Any) -> ResearchData:
        observed_calls.append(kwargs)
        if kwargs["query"] == "哈哈哈！！！":
            raise AppError(ErrorCode.QUERY_HAS_NO_CONTENT, "llm semantic no_content")
        on_rerank = kwargs.get("on_rerank")
        if on_rerank is not None:
            on_rerank()
        return ResearchData.model_validate(
            {
                "query": kwargs["query"],
                "kb_ids": kwargs["kb_ids"],
                "answer": "退款将在 3 个工作日内完成（E1）",
                "citations": [
                    {
                        "text": "退款将在 3 个工作日内完成",
                        "evidence_ids": ["E1"],
                        "status": "supported",
                    }
                ],
                "materials": [
                    {
                        "chunk_id": "c1",
                        "document_id": doc_id,
                        "kb_id": scope.kb_id,
                        "content": "退款将在 3 个工作日内完成。",
                        "heading_path": "手册 > 1. 规则",
                        "score": 0.9,
                        "title": "manual",
                    }
                ],
                "plan": {"points": [{"point_id": "A1", "text": "退款时效"}], "queries": []},
                "rounds": {"searches": 1, "followup": 0},
                "coverage": {
                    "points": [{"point_id": "A1", "status": "supported", "evidence_ids": ["E1"]}],
                    "gaps": [],
                },
                "metadata": {
                    "plan_name": "research_fixed",
                    "duration_ms": 200,
                    "model_calls": 2,
                    "stop_reason": "evidence_complete",
                    "trace_id": "trace-s7",
                    "evidence_state": "complete",
                    "sub_search_degraded_reasons": [],
                },
            }
        )

    monkeypatch.setattr(research_gate, "research_retrieve", _fake_research_retrieve)

    res = await run_stage(
        "stage7",
        dataset,
        corpus,
        dataset_id="s7-default",
        tenant_id="dev-eval-tenant",
        db=object(),
        isolation_backend=_FakeIsolationBackend(),
    )

    # 标点问句 "？？？" 在进入 research_retrieve 前即被 pre-LLM 硬闸拦截
    assert [c["query"] for c in observed_calls] == ["哈哈哈！！！", "退款几天完成？"]
    assert all(c["write_trace"] is False for c in observed_calls)
    assert all(c["limits"] == DEFAULT_RESEARCH_LIMITS for c in observed_calls)
    assert res.summary.intent_gate_report["no_content_blocked"] == 2
    assert res.operational["error_count"] == 0
    # 1 LLM call for semantic no_content + 2 LLM calls for valid question = 3
    assert res.operational["model_calls"] == {"embedding": 1, "rerank": 1, "llm": 3}
    assert res.summary.hit_at_1 == pytest.approx(1.0)
    assert res.operational["research_metrics"]["citation_traceability_rate"] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_run_stage_7_aborts_immediately_on_fatal_upstream_billing_error(
    tmp_path: Path,
) -> None:
    """Stage 7 命中不可重试的上游账务欠费致命错时立即熔断，停止后续题目。"""
    from app.core.exceptions import AppError, ErrorCode

    doc_text = "# 手册\n\n## 规则\n\n退款需在七日内提交。\n"
    corpus = {"doc": doc_text}
    unit = AnswerUnit(
        document="doc",
        start=doc_text.index("退款需在七日内提交。"),
        end=len(doc_text.rstrip()),
        heading_path="手册 > 规则",
    )
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=tuple(
            EvalQuestion(id=f"q{i}", type="concept", query=f"研究问题{i}", relevant=(unit,))
            for i in range(1, 5)
        ),
    )

    calls: list[str] = []

    async def _fatal_research(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs["query"])
        raise AppError(
            ErrorCode.MODEL_CALL_FAILED,
            data={
                "upstream": {
                    "provider": "ark",
                    "capability": "llm",
                    "status_code": 403,
                    "upstream_code": "AccountOverdueError",
                    "retryable": False,
                    "category": "billing",
                }
            },
        )

    out_dir = tmp_path / "stage7_aborted"
    res = await run_stage(
        "stage7",
        dataset,
        corpus,
        dataset_id="circuit-s7",
        tenant_id="dev-eval-tenant",
        output_dir=out_dir,
        isolation_backend=_FakeIsolationBackend(),
        research_fn=_fatal_research,
    )

    assert len(calls) == 1
    assert res.operational["aborted"] is True
    assert res.operational["fault_provider"] == "ark"
    assert res.operational["fault_capability"] == "llm"
    assert res.operational["upstream_code"] == "AccountOverdueError"
    assert res.summary.count == 0
    assert res.summary.hit_at_1 is None
