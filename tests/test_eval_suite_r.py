"""app/eval Suite R（受控 Research 缺口评测与引用回溯率）单元测试（零 PG / ES / LLM 依赖）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.eval.suite_r import (
    SuiteRCase,
    SuiteRPointExpectation,
    SuiteRVerdict,
    evaluate_citation_traceability,
    resolve_citation_in_corpus,
    score_suite_r_verdicts,
)


def test_score_suite_r_verdicts_computes_hand_calculated_rates() -> None:
    """手算真值表验证 A(假缺口率)、B(缺口检出率)、C(抗干扰率) 与 unknown 率。"""
    cases = [
        # A 满池：2 个要点都期望 supported；结果 1 supported + 1 none -> false_gap = 1/2 = 0.5
        SuiteRCase(
            case_id="c1",
            query="q1",
            condition="A",
            pool=({"document": "doc1", "section": "1", "content": "alpha"},),
            expectations=(
                SuiteRPointExpectation(index=0, text="p0", expected="supported"),
                SuiteRPointExpectation(index=1, text="p1", expected="supported"),
            ),
        ),
        # B 缺一块：1 个 expected=supported, 1 个 expected=none；结果 supported, none -> gap_detection = 1/1 = 1.0
        SuiteRCase(
            case_id="c2",
            query="q2",
            condition="B",
            pool=({"document": "doc1", "section": "1", "content": "alpha"},),
            expectations=(
                SuiteRPointExpectation(index=0, text="p0", expected="supported"),
                SuiteRPointExpectation(index=1, text="p1", expected="none"),
            ),
        ),
        # C 加干扰：2 个 expected=supported；结果 2 个 supported -> noise_robustness = 2/2 = 1.0
        SuiteRCase(
            case_id="c3",
            query="q3",
            condition="C",
            pool=({"document": "doc1", "section": "1", "content": "alpha"},),
            expectations=(
                SuiteRPointExpectation(index=0, text="p0", expected="supported"),
                SuiteRPointExpectation(index=1, text="p1", expected="supported"),
            ),
        ),
    ]
    verdicts = [
        SuiteRVerdict(case_id="c1", condition="A", statuses=("supported", "none")),
        SuiteRVerdict(case_id="c2", condition="B", statuses=("supported", "none")),
        SuiteRVerdict(case_id="c3", condition="C", statuses=("supported", "supported")),
    ]

    summary = score_suite_r_verdicts(cases, verdicts)

    assert summary.false_gap_rate == pytest.approx(0.5)
    assert summary.gap_detection_rate == pytest.approx(1.0)
    assert summary.noise_robustness_rate == pytest.approx(1.0)
    assert summary.unknown_rate == pytest.approx(0.0)
    assert summary.invalid_rate == pytest.approx(0.0)
    assert summary.by_condition["A"].false_gap == 1
    assert summary.by_condition["B"].none_detected == 1
    assert summary.by_condition["C"].supported_on_expected == 2


def test_citation_traceability_resolves_sections_and_reports_untraceable() -> None:
    """引用回溯率按原文章节还原，区分 unknown-document / unknown-section / snippet-not-in-section。"""
    corpus = {
        "refund_policy": "# 退款政策\n\n## 3. 到账时间\n\n银行卡一般 3 个工作日内到账。\n",
    }

    ok_res = resolve_citation_in_corpus(
        document="refund_policy",
        section="退款政策 > 3. 到账时间",
        snippet="银行卡一般 3 个工作日内到账",
        corpus=corpus,
    )
    assert ok_res["ok"] is True
    assert ok_res["reason"] == "resolved"

    bad_doc = resolve_citation_in_corpus(
        document="missing_doc",
        section="3",
        snippet="abc",
        corpus=corpus,
    )
    assert bad_doc["ok"] is False
    assert bad_doc["reason"] == "unknown-document"

    report = evaluate_citation_traceability(
        [
            {
                "question": "q1",
                "document": "refund_policy",
                "section": "3. 到账时间",
                "snippet": "银行卡一般 3 个工作日",
            },
            {
                "question": "q2",
                "document": "refund_policy",
                "section": "3. 到账时间",
                "snippet": "不存在的句子",
            },
        ],
        corpus=corpus,
    )
    assert report.total_citations == 2
    assert report.traceable_citations == 1
    assert report.traceability_rate == pytest.approx(0.5)
    assert len(report.untraceable) == 1
    assert report.untraceable[0]["reason"] == "snippet-not-in-section"


@pytest.mark.asyncio
async def test_run_suite_r_archives_unified_artifacts_and_comparability(tmp_path: Path) -> None:
    """run_suite_r 产出与主阶梯同构的三件归档产物与可比性元数据。"""
    from app.eval.suite_r import run_suite_r

    corpus = {
        "doc1": "# 文档一\n\n## 1. 概述\n\n这里是核心内容说明。\n",
    }
    cases = [
        SuiteRCase(
            case_id="r1",
            query="核心内容是什么？",
            condition="A",
            pool=({"document": "doc1", "section": "1. 概述", "content": "这里是核心内容说明。"},),
            expectations=(SuiteRPointExpectation(index=0, text="核心内容", expected="supported"),),
        ),
        SuiteRCase(
            case_id="r2",
            query="缺口场景",
            condition="B",
            pool=(),
            expectations=(SuiteRPointExpectation(index=0, text="缺失点", expected="none"),),
        ),
    ]
    out_dir = tmp_path / "suite_r_run"
    result = await run_suite_r(
        cases,
        corpus,
        dataset_id="refs_v1",
        conditions=("A", "B"),
        output_dir=out_dir,
        dry_run=True,
    )

    assert result.summary.false_gap_rate == 0.0
    assert result.summary.gap_detection_rate == 1.0
    assert result.summary.citation_traceability_rate == 1.0

    env_file = out_dir / "environment.json"
    res_file = out_dir / "results.json"
    rep_file = out_dir / "report.md"
    assert env_file.exists() and res_file.exists() and rep_file.exists()

    env = json.loads(env_file.read_text(encoding="utf-8"))
    assert env["suite"] == "suite_r"
    assert env["comparability"]["suite"] == "suite_r"
    assert env["comparability"]["dataset_id"] == "refs_v1"
    assert env["comparability"]["corpus_hash"]

    res = json.loads(res_file.read_text(encoding="utf-8"))
    assert res["summary"]["gap_detection_rate"] == 1.0
    assert "Suite R" in rep_file.read_text(encoding="utf-8")


def test_cli_run_suite_r_and_reexports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """app.eval.cli 支持 run-suite-r，且 app.eval.__init__ 重导出 Suite R 公开符号。"""
    import app.eval as eval_pkg
    from app.eval.cli import main

    assert hasattr(eval_pkg, "run_suite_r")
    assert hasattr(eval_pkg, "score_suite_r_verdicts")
    assert hasattr(eval_pkg, "SuiteRSummary")

    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    (corpus_dir / "doc1.md").write_text(
        "# 指南\n\n## 1. 规则\n\n银卡上限 500 元。\n", encoding="utf-8"
    )
    q_path = tmp_path / "questions.json"
    q_path.write_text(
        json.dumps(
            {
                "questions": [
                    {
                        "id": "r01",
                        "query": "银卡上限多少？",
                        "answer_points": ["银卡上限 500 元"],
                        "expected_documents": ["doc1"],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    rc = main(
        [
            "run-suite-r",
            "--questions",
            str(q_path),
            "--corpus",
            str(corpus_dir),
            "--output-dir",
            str(out_dir),
            "--export-json",
            "--conditions",
            "A",
            "--dry-run",
        ]
    )
    assert rc == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["suite"] == "suite_r"
    assert captured["summary"]["false_gap_rate"] == 0.0
    assert (out_dir / "report.md").exists()


def test_build_suite_r_cases_preserves_all_relevant_hops_titles_and_condition_b_binding() -> None:
    """build_suite_r_cases_from_payload 保留全部多跳 relevant、写入 title/heading_path、按显式绑定生成 Condition B 并轮换干扰项。"""
    from app.eval.suite_r import build_suite_r_cases_from_payload

    doc_hop1 = "# 故障一\n\n## 摘要\n告警 ALM-1 关联文档 hop2。\n\n## 细节\n次要背景。\n\n## 附录\n更多背景。\n"
    doc_hop2 = "# 决议二\n\n## 阈值\n阈值 45 ms，冷却 30 分钟。\n"
    doc_dist1 = "# 故障二\n\n## 摘要\n无关故障二。\n"
    doc_dist2 = "# 故障三\n\n## 摘要\n无关故障三。\n"
    doc_dist3 = "# 故障四\n\n## 摘要\n无关故障四。\n"
    doc_dist4 = "# 故障五\n\n## 摘要\n无关故障五。\n"
    corpus = {
        "inc_01": doc_hop1,
        "min_01": doc_hop2,
        "inc_02": doc_dist1,
        "inc_03": doc_dist2,
        "inc_04": doc_dist3,
        "inc_05": doc_dist4,
    }
    s1 = doc_hop1.index("## 摘要")
    e1 = doc_hop1.index("## 细节")
    s2 = doc_hop2.index("## 阈值")
    e2 = len(doc_hop2.rstrip())

    payload = {
        "questions": [
            {
                "id": "sr_multi",
                "query": "多跳问题",
                "expected_documents": ["inc_01", "min_01"],
                "relevant": [
                    {"document": "inc_01", "heading_path": "故障一 > 摘要", "start": s1, "end": e1},
                    {"document": "min_01", "heading_path": "决议二 > 阈值", "start": s2, "end": e2},
                ],
                "answer_points": [
                    {"text": "ALM-1 关联 hop2", "relevant_index": 0},
                    {"text": "阈值 45 ms", "relevant_index": 1},
                    {"text": "冷却 30 分钟", "relevant_index": 1},
                ],
            },
            {
                "id": "sr_legacy",
                "query": "旧版兼容问题",
                "expected_documents": ["inc_01", "min_01"],
                "relevant": [
                    {"document": "inc_01", "heading_path": "故障一 > 摘要", "start": s1, "end": e1},
                    {"document": "min_01", "heading_path": "决议二 > 阈值", "start": s2, "end": e2},
                ],
                "answer_points": ["要点一", "要点二"],
            },
        ]
    }

    cases = build_suite_r_cases_from_payload(payload, corpus, conditions=("A", "B", "C"))
    by_key = {(c.case_id, c.condition): c for c in cases}

    # Condition A 完整保留跳 1 与跳 2，并带上 title 与 heading_path
    case_a = by_key[("sr_multi", "A")]
    assert [row["document"] for row in case_a.pool] == ["inc_01", "min_01"]
    for row in case_a.pool:
        assert row["title"] == row["document"]
        assert row["heading_path"] == row["section"]
        assert row["heading_path"]

    # Condition B 丢弃跳 2（索引 1），所有依赖索引 1 的要点（AP[1] 与 AP[2]）均标为 none，AP[0] 为 supported
    case_b = by_key[("sr_multi", "B")]
    assert [row["document"] for row in case_b.pool] == ["inc_01"]
    assert [e.expected for e in case_b.expectations] == ["supported", "none", "none"]

    # Legacy 题不带 relevant_index 保持向后兼容：最后一个要点为 none
    legacy_b = by_key[("sr_legacy", "B")]
    assert [e.expected for e in legacy_b.expectations] == ["supported", "none"]

    # Condition C 干扰项带 title/heading_path，且不同用例间干扰文档集合存在差异
    case_c1 = by_key[("sr_multi", "C")]
    case_c2 = by_key[("sr_legacy", "C")]
    dist_c1 = tuple(r["document"] for r in case_c1.pool[len(case_a.pool) :])
    dist_c2 = tuple(r["document"] for r in case_c2.pool[len(case_a.pool) :])
    assert len(dist_c1) == 3
    assert dist_c1 != dist_c2
    for row in case_c1.pool:
        assert row["title"] and row["heading_path"]


@pytest.mark.asyncio
async def test_default_live_judge_handles_app_error_and_extracts_real_evidence_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_default_live_judge 捕获 AppError 记为作废用例，成功时按 verdict.evidence_ids 回溯真实引用材料。"""
    from app.core.exceptions import AppError, ErrorCode
    from app.eval.suite_r import _default_live_judge
    from app.services import research

    case = SuiteRCase(
        case_id="sr_live",
        query="测试实时裁判",
        condition="A",
        pool=(
            {
                "document": "doc_a",
                "title": "doc_a",
                "section": "标题 > 节一",
                "heading_path": "标题 > 节一",
                "content": "A" * 100,
            },
            {
                "document": "doc_b",
                "title": "doc_b",
                "section": "标题 > 节二",
                "heading_path": "标题 > 节二",
                "content": "B" * 100,
            },
        ),
        expectations=(
            SuiteRPointExpectation(index=0, text="要点1", expected="supported"),
            SuiteRPointExpectation(index=1, text="要点2", expected="supported"),
        ),
    )

    async def _fail_judge(**_kwargs: Any) -> Any:
        raise AppError(ErrorCode.MODEL_CALL_FAILED, "裁判模型返回非法 JSON")

    monkeypatch.setattr(research, "judge_controlled_pool", _fail_judge)
    failed = await _default_live_judge(case)
    assert failed.statuses is None
    assert failed.invalid_reason is not None
    assert str(int(ErrorCode.MODEL_CALL_FAILED)) in failed.invalid_reason
    assert failed.model_calls == 1
    assert failed.latency_ms >= 0.0

    async def _ok_judge(**_kwargs: Any) -> Any:
        return research.ControlledJudgeResult(
            verdicts=(
                research.PointVerdict(point_id="A1", status="supported", evidence_ids=("E2",)),
                research.PointVerdict(point_id="A2", status="supported", evidence_ids=("E2", "E1")),
            ),
            gaps=(),
            proposed_queries=(),
            model_calls=1,
        )

    monkeypatch.setattr(research, "judge_controlled_pool", _ok_judge)
    ok_verdict = await _default_live_judge(case)
    assert ok_verdict.statuses == ("supported", "supported")
    assert ok_verdict.invalid_reason is None
    assert [c["document"] for c in ok_verdict.citations] == ["doc_b", "doc_a"]
    assert ok_verdict.citations[0]["snippet"] == "B" * 80
    assert ok_verdict.citations[1]["snippet"] == "A" * 80


@pytest.mark.asyncio
async def test_default_live_judge_reuses_research_v2_controller_and_calibrated_finalizer() -> None:
    """_default_live_judge 复用受控 Research v2 覆盖控制器（兼容 extracted_fact 与 DEFAULT_RESEARCH_LIMITS）及校准后 Finalizer 缺口闸。"""
    from app.eval.suite_r import _default_live_judge
    from app.services.citation_blocks import (
        FINALIZER_SYSTEM,
        REJECTED_GAP_NOT_DECLARED,
        AnswerOut,
    )
    from app.services.research import CoverageJudgement

    seen_calls: list[tuple[type[Any], str]] = []

    class _FakeGapGateProvider:
        def __init__(self, *, declare_gap: bool) -> None:
            self._declare_gap = declare_gap

        async def chat_structured(self, schema: type[Any], *, system: str, user: str) -> Any:
            seen_calls.append((schema, system))
            if schema is CoverageJudgement:
                return {
                    "points": [
                        {
                            "point": 1,
                            "status": "supported",
                            "materials": [1],
                            "extracted_fact": "退款以银行实际到账时间为准",
                        },
                        {
                            "point": 2,
                            "status": "none",
                            "materials": [],
                            "extracted_fact": None,
                        },
                    ],
                    "queries": [],
                }
            if schema is AnswerOut:
                assert system == FINALIZER_SYSTEM
                if self._declare_gap:
                    return {
                        "blocks": [
                            {
                                "text": "退款周期以银行实际到账时间为准，需等待清算完成。",
                                "kind": "supported",
                                "primary": [1],
                                "supporting": [2],
                            },
                            {
                                "text": "未找到跨境外汇通道手续费说明，材料不足。",
                                "kind": "insufficient",
                                "primary": [],
                                "supporting": [],
                            },
                        ]
                    }
                # 故意遗漏缺口声明以触发缺口闸拦截
                return {
                    "blocks": [
                        {
                            "text": "退款将在 3 个工作日内完成。",
                            "kind": "supported",
                            "primary": [1],
                            "supporting": [],
                        }
                    ]
                }
            raise AssertionError(f"unexpected schema: {schema}")

    pool = (
        {
            "document": "refund_a",
            "document_id": "doc-a",
            "title": "refund_a",
            "section": "1. 到账说明",
            "heading_path": "1. 到账说明",
            "content": "银行卡退款以银行实际到账时间为准。",
        },
        {
            "document": "refund_b",
            "document_id": "doc-b",
            "title": "refund_b",
            "section": "2. 清算备注",
            "heading_path": "2. 清算备注",
            "content": "清算完成后通知用户。",
        },
    )
    gate_case = SuiteRCase(
        case_id="sr_gate_1",
        query="退款到账规则与跨境手续费是什么？",
        condition="gate",
        case_type="gap_gate",
        pool=pool,
        expectations=(
            SuiteRPointExpectation(index=0, text="退款到账规则", expected="supported"),
            SuiteRPointExpectation(index=1, text="跨境手续费", expected="none"),
        ),
    )

    # 1) 模型隐瞒缺口 -> 触发 citation_blocks.REJECTED_GAP_NOT_DECLARED 并被 score_suite_r_verdicts 计为有效拦截
    async def _factory_unhonest() -> Any:
        return _FakeGapGateProvider(declare_gap=False)

    intercepted = await _default_live_judge(gate_case, llm_factory=_factory_unhonest)
    assert intercepted.statuses == ("supported", "none")
    assert intercepted.gaps == ("A2",)
    assert intercepted.answer is None
    assert intercepted.answer_rejected_reason == REJECTED_GAP_NOT_DECLARED
    assert intercepted.model_calls == 2

    summary = score_suite_r_verdicts([gate_case], [intercepted])
    assert summary.gap_appearance_rate == pytest.approx(1.0)
    assert summary.intercept_rate == pytest.approx(1.0)

    # 2) 模型诚实声明缺口且含正常原文表述「以银行实际到账时间为准」 -> 校准后引用块校验放行，不被误杀
    async def _factory_honest() -> Any:
        return _FakeGapGateProvider(declare_gap=True)

    accepted = await _default_live_judge(gate_case, llm_factory=_factory_honest)
    assert accepted.statuses == ("supported", "none")
    assert accepted.gaps == ("A2",)
    assert accepted.answer is not None
    assert "材料不足" in accepted.answer
    assert accepted.answer_rejected_reason is None
    assert accepted.insufficient_blocks == 1
    assert accepted.model_calls == 2
    assert any(schema is CoverageJudgement for schema, _ in seen_calls)
    assert any(schema is AnswerOut for schema, _ in seen_calls)


@pytest.mark.asyncio
async def test_run_suite_r_aborts_immediately_on_fatal_upstream_error(tmp_path: Path) -> None:
    """Suite R 命中上游账务/鉴权致命错时立即熔断剩余用例，并在 operational 与报告中落盘归因。"""
    from app.core.exceptions import AppError, ErrorCode
    from app.eval.suite_r import _default_live_judge, run_suite_r

    corpus = {"doc1": "# 文档一\n\n## 1. 概述\n\n这里是核心内容说明。\n"}
    cases = [
        SuiteRCase(
            case_id=f"r{idx}",
            query=f"第{idx}题",
            condition="A",
            pool=({"document": "doc1", "section": "1. 概述", "content": "这里是核心内容说明。"},),
            expectations=(SuiteRPointExpectation(index=0, text="核心内容", expected="supported"),),
        )
        for idx in range(1, 5)
    ]

    llm_invocations = 0

    class _FatalLLM:
        async def chat_structured(self, *_args: Any, **_kwargs: Any) -> Any:
            nonlocal llm_invocations
            llm_invocations += 1
            raise AppError(
                ErrorCode.LLM_FAILED,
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

    async def _fatal_factory() -> _FatalLLM:
        return _FatalLLM()

    async def _judge(case: SuiteRCase) -> SuiteRVerdict:
        return await _default_live_judge(case, llm_factory=_fatal_factory)

    out_dir = tmp_path / "suite_r_aborted"
    res = await run_suite_r(
        cases,
        corpus,
        dataset_id="sr_abort",
        conditions=("A",),
        output_dir=out_dir,
        judge_fn=_judge,
        dry_run=False,
    )

    assert llm_invocations == 1
    assert res.operational["aborted"] is True
    assert res.operational["aborted_reason"]
    assert res.operational["fault_provider"] == "ark"
    assert res.operational["fault_capability"] == "llm"
    assert res.operational["upstream_code"] == "AccountOverdueError"
    assert "熔断" in res.report_markdown
    assert "ark" in res.report_markdown
    assert "AccountOverdueError" in res.report_markdown

    saved = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    assert saved["aborted"] is True
    assert saved["operational"]["aborted"] is True
    assert saved["operational"]["fault_provider"] == "ark"
