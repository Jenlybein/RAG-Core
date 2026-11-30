"""app/eval Suite R（受控 Research 缺口评测与引用回溯率）单元测试（零 PG / ES / LLM 依赖）。"""

from __future__ import annotations

import json
from pathlib import Path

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
