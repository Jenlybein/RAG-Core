"""app/eval 数据集加载、区间派生与校验的纯单元测试。"""

from __future__ import annotations

from app.eval.dataset import (
    calibrate_questions_payload,
    derive_heading_spans,
    validate_dataset,
)


def test_derive_heading_spans_ignores_code_fences_and_respects_section_levels() -> None:
    """代码块内的 # 注释不误判为标题；h3 止于下个 h1..h3，h4 止于下个 h1..h4。"""

    md = (
        "# 文档\n\n"
        "## 第一节\n\n"
        "```python\n# not a heading\nx = 1\n```\n\n"
        "### 子节A\n\n"
        "#### 细节1\n内容1\n\n"
        "#### 细节2\n内容2\n\n"
        "## 第二节\n结束\n"
    )
    spans = derive_heading_spans(md)

    assert "文档 > 第一节" in spans
    sec1 = md[spans["文档 > 第一节"].start : spans["文档 > 第一节"].end]
    assert sec1.startswith("## 第一节")
    assert "# not a heading" in sec1
    assert "### 子节A" not in sec1

    # h3 包含其下的 h4，直到 ## 第二节
    sub_a = md[spans["文档 > 第一节 > 子节A"].start : spans["文档 > 第一节 > 子节A"].end]
    assert "#### 细节1" in sub_a
    assert "#### 细节2" in sub_a
    assert "## 第二节" not in sub_a

    # h4 只包含自身到下一个 h4
    det1 = md[
        spans["文档 > 第一节 > 子节A > 细节1"].start : spans["文档 > 第一节 > 子节A > 细节1"].end
    ]
    assert det1 == "#### 细节1\n内容1"


def test_calibrate_and_validate_dataset_preserves_fields_and_catches_bad_spans() -> None:
    """自动派生区间保留原有字段；越界区间与 absent 误标注必须校验失败。"""

    corpus = {"doc_a": "# 标题\n\n## 章节一\n这是正文内容。\n\n## 章节二\n另一段。\n"}
    raw = {
        "k": 5,
        "questions": [
            {
                "id": "q1",
                "type": "exact_code",
                "query": "问章节一",
                "relevant": [{"document": "doc_a", "heading_path": "标题 > 章节一"}],
                "trap": [{"document": "doc_a", "heading_path": "标题 > 章节二"}],
                "note": "保留注释",
            },
            {
                "id": "q2",
                "type": "absent",
                "query": "库里没有",
                "relevant": [],
            },
        ],
    }

    calibrated = calibrate_questions_payload(raw, corpus)
    q1 = calibrated["questions"][0]
    assert q1["note"] == "保留注释"
    assert q1["relevant"][0]["heading_path"] == "标题 > 章节一"
    assert "这是正文内容" in corpus["doc_a"][q1["relevant"][0]["start"] : q1["relevant"][0]["end"]]
    assert "另一段" in corpus["doc_a"][q1["trap"][0]["start"] : q1["trap"][0]["end"]]

    report = validate_dataset(calibrated, corpus)
    assert report.ok is True
    assert report.problems == []
    assert report.stats["questions"] == 2
    assert report.stats["answerable"] == 1

    # 越界区间必须报错
    bad = {
        "k": 5,
        "questions": [
            {
                "id": "q_bad",
                "type": "colloquial",
                "query": "越界",
                "relevant": [{"document": "doc_a", "start": 0, "end": 99999}],
            }
        ],
    }
    bad_report = validate_dataset(bad, corpus)
    assert bad_report.ok is False
    assert any("q_bad" in p for p in bad_report.problems)


def test_repo_questions_json_has_calibrated_spans_and_passes_validation() -> None:
    """仓库内 eval/questions.json 全部 201 题均已补齐合法字符区间并通过校验（含 34 道改写专项题 + 30 道多要点复合题）。"""
    from collections import Counter
    from pathlib import Path

    from app.eval.dataset import load_corpus, load_dataset

    repo_root = Path(__file__).resolve().parents[1]
    questions_path = repo_root / "eval" / "questions.json"
    corpus_dir = repo_root / "eval" / "corpus"

    dataset = load_dataset(questions_path, corpus_dir)
    assert len(dataset.questions) == 201
    type_counts = Counter(q.type for q in dataset.questions)
    assert type_counts["noisy_context"] == 10
    assert type_counts["symptom_to_term"] == 10
    assert type_counts["jargon_cross_lang"] == 8
    assert type_counts["implicit_constraint"] == 6
    assert type_counts["multi_entity_compare"] == 8
    assert type_counts["cross_doc_compound"] == 10
    assert type_counts["multi_symptom_triage"] == 6
    assert type_counts["cross_doc_policy_chain"] == 6
    corpus = load_corpus(corpus_dir)
    spans_by_doc = {doc: derive_heading_spans(text) for doc, text in corpus.items()}
    new_multi_types = {
        "multi_entity_compare",
        "cross_doc_compound",
        "multi_symptom_triage",
        "cross_doc_policy_chain",
    }
    for q in dataset.questions:
        if q.type in new_multi_types:
            assert 2 <= len(q.relevant) <= 4, f"{q.id}: 多要点新题应含 2-4 个金标单元"
        for unit in (*q.relevant, *q.trap):
            assert 0 <= unit.start < unit.end <= len(corpus[unit.document])
            if q.type in new_multi_types:
                expected_span = spans_by_doc[unit.document][unit.heading_path]
                assert (unit.start, unit.end) == (expected_span.start, expected_span.end)


def test_offline_cli_validate_and_score(tmp_path) -> None:
    """离线 CLI 入口可完成数据集校验与纯内存算分，无需 PG/ES/LLM。"""
    import json

    from app.eval.cli import main

    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    (corpus_dir / "doc1.md").write_text("# 标题\n\n## 第一节\n核心答案内容。\n", encoding="utf-8")

    q_path = tmp_path / "questions.json"
    q_path.write_text(
        json.dumps(
            {
                "k": 5,
                "questions": [
                    {
                        "id": "q1",
                        "type": "colloquial",
                        "query": "核心答案是什么",
                        "relevant": [{"document": "doc1", "start": 5, "end": 18}],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    assert main(["validate", "--questions", str(q_path), "--corpus", str(corpus_dir)]) == 0

    results_path = tmp_path / "results.json"
    results_path.write_text(
        json.dumps(
            {
                "q1": [
                    {
                        "chunk_id": "c1",
                        "document": "doc1",
                        "text": "核心答案内容",
                        "start": 5,
                        "end": 18,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "score",
                "--questions",
                str(q_path),
                "--corpus",
                str(corpus_dir),
                "--input",
                str(results_path),
            ]
        )
        == 0
    )


def test_dataset_optional_slice_loads_and_validates(tmp_path) -> None:
    """EvalQuestion 支持可选 slice 字段；校验器接受空/字符串 slice 并拒绝非字符串。"""
    import json

    from app.eval.dataset import load_dataset

    corpus = {"doc1": "# 标题\n\n## 第一节\n核心答案内容。\n"}
    payload = {
        "k": 5,
        "questions": [
            {
                "id": "q1",
                "type": "exact_code",
                "slice": "rewrite_target",
                "query": "显式切片题",
                "relevant": [{"document": "doc1", "start": 5, "end": 18}],
            },
            {
                "id": "q2",
                "type": "colloquial",
                "slice": "",
                "query": "缺省切片题",
                "relevant": [{"document": "doc1", "start": 5, "end": 18}],
            },
        ],
    }
    report = validate_dataset(payload, corpus)
    assert report.ok is True

    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    (corpus_dir / "doc1.md").write_text(corpus["doc1"], encoding="utf-8")
    q_path = tmp_path / "questions.json"
    q_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    ds = load_dataset(q_path, corpus_dir)
    assert ds.questions[0].slice == "rewrite_target"
    assert ds.questions[1].slice == ""

    bad_payload = {
        "k": 5,
        "questions": [
            {
                "id": "q_bad",
                "type": "exact_code",
                "slice": 123,
                "query": "非法切片类型",
                "relevant": [{"document": "doc1", "start": 5, "end": 18}],
            }
        ],
    }
    bad_report = validate_dataset(bad_payload, corpus)
    assert bad_report.ok is False
    assert any("slice" in p for p in bad_report.problems)
