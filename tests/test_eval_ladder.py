"""app/eval 渐进式阶段阶梯编排与证据报告的单元测试（零 PG / ES / LLM 依赖）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.eval.budget import BudgetExceededError, BudgetThresholds
from app.eval.dataset import EvalDataset, EvalQuestion, compute_corpus_hash
from app.eval.ladder import parse_stage_selection, run_ladder
from app.eval.scoring import AnswerUnit
from tests.test_eval_isolation import _FakeIsolationBackend


def test_parse_stage_selection_handles_all_lists_and_ranges() -> None:
    """支持 all、逗号列表、数字简写与区间写法（0-7），并按阶梯顺序去重输出。"""
    assert parse_stage_selection(None) == (
        "stage0",
        "stage1",
        "stage2",
        "stage3",
        "stage4",
        "stage5",
        "stage6",
        "stage7",
    )
    assert parse_stage_selection("all") == (
        "stage0",
        "stage1",
        "stage2",
        "stage3",
        "stage4",
        "stage5",
        "stage6",
        "stage7",
    )
    assert parse_stage_selection("0-7") == (
        "stage0",
        "stage1",
        "stage2",
        "stage3",
        "stage4",
        "stage5",
        "stage6",
        "stage7",
    )
    assert parse_stage_selection("stage4, stage2, 0, 7") == (
        "stage0",
        "stage2",
        "stage4",
        "stage7",
    )
    assert parse_stage_selection("stage2..stage5") == ("stage2", "stage3", "stage4", "stage5")
    assert parse_stage_selection("0-2,4") == ("stage0", "stage1", "stage2", "stage4")

    with pytest.raises(ValueError, match="不支持的评测阶段"):
        parse_stage_selection("stage0,stage9")


@pytest.mark.asyncio
async def test_run_ladder_full_0_to_7_captures_small2big_delta_and_stage7_report(
    tmp_path: Path,
) -> None:
    """跑通 Stage 0~7 完整阶梯，产出 small2big 体积对比、Stage 6/7 @delivered 对照与 Stage 7 Research 汇总报告。"""
    doc_text = (
        "# 知识库指南\n\n"
        "## 召回策略\n\n"
        "向量召回负责语义匹配。\n"
        "关键词召回负责精确术语。\n"
        "父节折叠会把同节上下文一起交付给模型，带来更高召回但也增加交付字符数。\n"
    )
    corpus = {"kb_guide": doc_text}
    c_hash = compute_corpus_hash(corpus)
    sec_start = doc_text.index("## 召回策略")
    sec_end = len(doc_text.rstrip())

    dataset = EvalDataset(
        k=5,
        corpus_hash=c_hash,
        questions=(
            EvalQuestion(
                id="q1",
                type="concept",
                query="父节折叠有什么代价？",
                relevant=(AnswerUnit(document="kb_guide", start=sec_start, end=sec_end),),
            ),
        ),
    )
    backend = _FakeIsolationBackend()

    async def fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        doc_id = next(did for did, d in backend.docs.items() if d.kb_id == kwargs["kb_ids"][0])
        options = kwargs["options"]
        # Stage 4/5 开启 fold_to_sections：返回更长的整节内容以模拟 small2big 膨胀
        if options.fold_to_sections:
            content = (
                "向量召回负责语义匹配。\n"
                "关键词召回负责精确术语。\n"
                "父节折叠会把同节上下文一起交付给模型，带来更高召回但也增加交付字符数。"
            )
        else:
            content = "父节折叠会把同节上下文一起交付给模型，带来更高召回但也增加交付字符数。"

        meta_retrieval: dict[str, Any] = {
            "mode": options.mode,
            "degraded": False,
            "rerank": {"applied": True} if options.rerank else None,
        }
        if kwargs["query_variant"] == "rewrite":
            meta_retrieval["query_optimization"] = {
                "rewrite_applied": True,
                "recall_queries": [kwargs["query"], "small2big 上下文膨胀"],
            }
        return {
            "query": kwargs["query"],
            "kb_ids": kwargs["kb_ids"],
            "retrieved_chunks": [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "content": content,
                    "heading_path": "知识库指南 > 召回策略",
                    "chunk_type": "text",
                }
            ],
            "metadata": {"retrieval": meta_retrieval},
        }

    async def fake_decompose(**kwargs: Any) -> dict[str, Any]:
        doc_id = next(did for did, d in backend.docs.items() if d.kb_id == kwargs["kb_ids"][0])
        on_rerank = kwargs.get("on_rerank")
        if on_rerank is not None:
            on_rerank()
            on_rerank()
        return {
            "query": kwargs["query"],
            "kb_ids": kwargs["kb_ids"],
            "retrieved_chunks": [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "content": (
                        "向量召回负责语义匹配。\n"
                        "关键词召回负责精确术语。\n"
                        "父节折叠会把同节上下文一起交付给模型，带来更高召回但也增加交付字符数。"
                    ),
                    "heading_path": "知识库指南 > 召回策略",
                    "chunk_type": "text",
                }
            ],
            "metadata": {
                "retrieval": {
                    "mode": kwargs["options"].mode,
                    "degraded": False,
                    "decomposition": {
                        "points": ["p1", "p2"],
                        "queries": ["父节折叠", "上下文膨胀代价"],
                    },
                }
            },
        }

    async def fake_research(**kwargs: Any) -> dict[str, Any]:
        doc_id = next(did for did, d in backend.docs.items() if d.kb_id == kwargs["kb_ids"][0])
        on_rerank = kwargs.get("on_rerank")
        if on_rerank is not None:
            on_rerank()
            on_rerank()
        return {
            "query": kwargs["query"],
            "kb_ids": kwargs["kb_ids"],
            "answer": "父节折叠会把同节上下文一起交付给模型（E1）",
            "citations": [
                {
                    "text": "父节折叠会把同节上下文一起交付给模型",
                    "evidence_ids": ["E1"],
                    "status": "supported",
                }
            ],
            "materials": [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "content": (
                        "向量召回负责语义匹配。\n"
                        "关键词召回负责精确术语。\n"
                        "父节折叠会把同节上下文一起交付给模型，带来更高召回但也增加交付字符数。"
                    ),
                    "heading_path": "知识库指南 > 召回策略",
                    "chunk_type": "text",
                }
            ],
            "plan": {"points": [{"point_id": "A1", "text": "父节折叠代价"}], "queries": []},
            "rounds": {"searches": 2, "followup": 1},
            "coverage": {
                "points": [{"point_id": "A1", "status": "supported", "evidence_ids": ["E1"]}],
                "gaps": [],
            },
            "metadata": {
                "plan_name": "research_fixed",
                "duration_ms": 300,
                "model_calls": 3,
                "stop_reason": "evidence_complete",
                "trace_id": "t-ladder-s7",
                "evidence_state": "complete",
                "sub_search_degraded_reasons": [],
            },
        }

    out_dir = tmp_path / "ladder"
    res = await run_ladder(
        dataset,
        corpus,
        select="all",
        dataset_id="ladder-demo",
        output_dir=out_dir,
        isolation_backend=backend,
        retrieve_fn=fake_retrieve,
        decompose_fn=fake_decompose,
        research_fn=fake_research,
    )

    assert res.stages == (
        "stage0",
        "stage1",
        "stage2",
        "stage3",
        "stage4",
        "stage5",
        "stage6",
        "stage7",
    )
    assert len(res.stage_results) == 8
    assert res.comparability["corpus_hash"] == c_hash
    assert res.comparability["dataset_id"] == "ladder-demo"

    # Stage 3 vs Stage 4 small2big 体积对比必须存在且反映字符数膨胀
    assert res.small2big_delta is not None
    assert res.small2big_delta["avg_delivered_chars_delta"] > 0
    assert res.small2big_delta["avg_delivered_tokens_delta"] > 0
    assert res.small2big_delta["avg_delivered_chars_ratio"] > 1.0

    # 报告与归档产物齐全
    report = (out_dir / "report.md").read_text(encoding="utf-8")
    summary_json = json.loads((out_dir / "ladder_summary.json").read_text(encoding="utf-8"))
    assert "Stage 3 vs Stage 4" in report
    assert "small2big" in report
    assert "full_hit@5" in report
    assert "NDCG@5" in report
    assert "full_hit_per_1k_tokens" in report
    assert "能力分层矩阵（Stage × Slice）" in report
    assert "`core_regression`" in report
    assert "ndcg_at_k_delta" in res.small2big_delta
    assert "@delivered" in report
    assert "R@delivered" in report
    assert "full_hit@delivered" in report
    assert "Stage 7 `@k=5` vs `@delivered` 对照表" in report
    assert "Stage 7 受控 Research 质量与诚实度指标" in report
    assert "citation_traceability_rate" in report
    assert "run-ladder --select stage0,stage1,stage2,stage3,stage4,stage5,stage6,stage7" in report
    assert "run-stage --stage stage4 --dataset-id ladder-demo" in report
    assert "run-stage --stage stage7 --dataset-id ladder-demo" in report
    assert len(summary_json["stages"]) == 8
    s6_detail = next(d for d in summary_json["stages_detail"] if d["stage"] == "stage6")
    assert "delivered_summary" in s6_detail
    assert "delivered_metrics" in s6_detail
    s7_detail = next(d for d in summary_json["stages_detail"] if d["stage"] == "stage7")
    assert "delivered_summary" in s7_detail
    assert "delivered_metrics" in s7_detail
    assert s7_detail["research_metrics"]["citation_traceability_rate"] == pytest.approx(1.0)
    assert (out_dir / "stage0" / "report.md").is_file()
    assert (out_dir / "stage6" / "report.md").is_file()
    assert (out_dir / "stage7" / "report.md").is_file()


@pytest.mark.asyncio
async def test_run_ladder_enforces_budget_guardrail_before_execution() -> None:
    """跑前预算超限且未确认时直接阻断，零检索调用。"""
    corpus = {"doc": "# 标题\n\n正文。\n"}
    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="q1",
                type="fact",
                query="正文是什么？",
                relevant=(AnswerUnit(document="doc", start=0, end=7),),
            ),
        ),
    )
    backend = _FakeIsolationBackend()
    called = 0

    async def fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        nonlocal called
        called += 1
        return {"retrieved_chunks": [], "metadata": {"retrieval": {"degraded": False}}}

    with pytest.raises(BudgetExceededError):
        await run_ladder(
            dataset,
            corpus,
            select="stage5",
            thresholds=BudgetThresholds(max_llm_calls=0),
            confirm_budget=False,
            isolation_backend=backend,
            retrieve_fn=fake_retrieve,
        )
    assert called == 0

    # 显式确认后可执行
    res = await run_ladder(
        dataset,
        corpus,
        select="stage5",
        thresholds=BudgetThresholds(max_llm_calls=0),
        confirm_budget=True,
        isolation_backend=backend,
        retrieve_fn=fake_retrieve,
    )
    assert called == 1
    assert res.stages == ("stage5",)


def test_cli_estimate_and_run_ladder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI estimate 与 run-ladder 正确解析参数并处理预算拦截退出码。"""
    from app.eval import cli
    from app.eval.budget import estimate_ladder_budget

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

    rc = cli.main(
        [
            "estimate",
            "--select",
            "stage0,stage5,stage6",
            "--questions",
            str(q_path),
            "--corpus",
            str(c_dir),
            "--max-llm-calls",
            "1",
        ]
    )
    assert rc == 0
    est_out = json.loads(capsys.readouterr().out)
    assert est_out["total_llm_calls"] == 2
    assert est_out["requires_confirmation"] is True

    captured: dict[str, Any] = {}

    async def _fake_run_ladder_cli(args: Any) -> int:
        captured["select"] = args.select
        captured["confirm_budget"] = args.confirm_budget
        if not args.confirm_budget:
            est = estimate_ladder_budget(
                ["stage5"],
                question_count=1,
                thresholds=BudgetThresholds(max_llm_calls=0),
            )
            raise BudgetExceededError(est)
        print(json.dumps({"stages": ["stage5"], "ok": True}))
        return 0

    monkeypatch.setattr(cli, "_run_ladder_async", _fake_run_ladder_cli)

    rc_blocked = cli.main(
        [
            "run-ladder",
            "--select",
            "stage5",
            "--questions",
            str(q_path),
            "--corpus",
            str(c_dir),
        ]
    )
    assert rc_blocked == 2
    capsys.readouterr()

    rc_ok = cli.main(
        [
            "run-ladder",
            "--select",
            "stage5",
            "--questions",
            str(q_path),
            "--corpus",
            str(c_dir),
            "--confirm-budget",
        ]
    )
    assert rc_ok == 0
    assert captured["confirm_budget"] is True
    assert json.loads(capsys.readouterr().out)["stages"] == ["stage5"]


@pytest.mark.asyncio
async def test_run_ladder_renders_trap_report_and_intent_gate_report(tmp_path: Path) -> None:
    """阶梯 Markdown 报告显式渲染 trap_report 与 intent_gate_report。"""
    from app.core.exceptions import AppError, ErrorCode

    doc_text = "# 手册\n\n## 新规\n新规生效。\n\n## 旧规\n旧规废止。\n"
    corpus = {"handbook": doc_text}
    s_new = doc_text.index("## 新规")
    e_new = doc_text.index("## 旧规")
    s_old = doc_text.index("## 旧规")
    e_old = len(doc_text.rstrip())

    dataset = EvalDataset(
        k=5,
        corpus_hash=compute_corpus_hash(corpus),
        questions=(
            EvalQuestion(
                id="q_adv",
                type="adversarial_trap",
                slice="core_regression",
                query="现行规定是什么？",
                relevant=(AnswerUnit(document="handbook", start=s_new, end=e_new),),
                trap=(AnswerUnit(document="handbook", start=s_old, end=e_old),),
            ),
            EvalQuestion(
                id="q_nc",
                type="no_content",
                slice="negative_guard",
                query="！！！",
                relevant=(),
            ),
        ),
    )
    backend = _FakeIsolationBackend()

    async def fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        doc_id = next(did for did, d in backend.docs.items() if d.kb_id == kwargs["kb_ids"][0])
        if kwargs["query"] == "！！！":
            if kwargs["query_variant"] == "rewrite":
                raise AppError(ErrorCode.QUERY_HAS_NO_CONTENT, "无检索意图")
            return {"retrieved_chunks": [], "metadata": {"retrieval": {"degraded": False}}}
        return {
            "retrieved_chunks": [
                {
                    "chunk_id": "c-old",
                    "document_id": doc_id,
                    "content": "旧规废止。",
                    "heading_path": "手册 > 旧规",
                    "chunk_type": "text",
                }
            ],
            "metadata": {"retrieval": {"degraded": False}},
        }

    out_dir = tmp_path / "ladder_trap_gate"
    res = await run_ladder(
        dataset,
        corpus,
        select="stage4,stage5",
        dataset_id="hard-demo",
        output_dir=out_dir,
        confirm_budget=True,
        isolation_backend=backend,
        retrieve_fn=fake_retrieve,
    )
    report = res.report_markdown
    for token in (
        "trap_at_1_rate",
        "trap_in_top_k_count",
        "q_adv",
        "no_content_block_rate",
        "valid_false_refusal_rate",
    ):
        assert token in report


@pytest.mark.asyncio
async def test_run_ladder_aborts_remaining_stages_on_fatal_upstream_error(tmp_path: Path) -> None:
    """任一阶段触发上游账务/鉴权致命错熔断时，run_ladder 立刻中止后续阶段并透出归因与报告说明。"""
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
        questions=(
            EvalQuestion(id="q1", type="concept", query="退款规则", relevant=(unit,)),
            EvalQuestion(id="q2", type="concept", query="退款时限", relevant=(unit,)),
        ),
    )
    backend = _FakeIsolationBackend()
    executed_stages: list[str] = []

    async def _fatal_retrieve(**kwargs: Any) -> dict[str, Any]:
        executed_stages.append(str(kwargs.get("query_variant")))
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

    async def _never_decompose(**_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("stage5 熔断后绝不应继续执行 stage6")

    out_dir = tmp_path / "ladder_aborted"
    res = await run_ladder(
        dataset,
        corpus,
        select="stage5,stage6",
        dataset_id="ladder-abort",
        output_dir=out_dir,
        confirm_budget=True,
        isolation_backend=backend,
        retrieve_fn=_fatal_retrieve,
        decompose_fn=_never_decompose,
    )

    assert len(executed_stages) == 1
    assert len(res.stage_results) == 1
    assert res.stage_results[0].stage == "stage5"
    assert res.aborted is True
    assert res.aborted_stage == "stage5"
    assert res.aborted_reason
    assert res.fault_provider == "ark"
    assert res.fault_capability == "llm"
    assert res.upstream_code == "AccountOverdueError"

    summary_json = json.loads((out_dir / "ladder_summary.json").read_text(encoding="utf-8"))
    assert summary_json["aborted"] is True
    assert summary_json["aborted_stage"] == "stage5"
    assert summary_json["fault_provider"] == "ark"
    assert summary_json["fault_capability"] == "llm"
    assert summary_json["upstream_code"] == "AccountOverdueError"

    report = (out_dir / "report.md").read_text(encoding="utf-8")
    assert "熔断" in report
    assert "stage5" in report
    assert "ark" in report
    assert "AccountOverdueError" in report
