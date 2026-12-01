"""只读内置评测集注册表与隔离知识库路由的单元测试（#255）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.eval.isolation import (
    EVAL_KB_DESCRIPTION,
    EVAL_KB_NAME,
    build_eval_scope,
    prepare_eval_scope,
)
from app.eval.registry import (
    BUILTIN_DATASETS,
    DEFAULT_BUILTIN_DATASET_ID,
    BuiltinDatasetSpec,
    get_builtin_dataset,
    list_builtin_datasets,
    resolve_corpus_dir,
    resolve_kb_profile,
)
from tests.test_eval_isolation import _FakeIsolationBackend


def test_builtin_registry_exposes_golden_and_hard_distractor_specs() -> None:
    """注册表同时登记 golden-v1 与 hard-distractor-v1，且后者配置独立中性知识库描述与 Suite R 路径。"""
    assert DEFAULT_BUILTIN_DATASET_ID == "golden-v1"
    assert "golden-v1" in BUILTIN_DATASETS
    assert "hard-distractor-v1" in BUILTIN_DATASETS

    golden = get_builtin_dataset("golden-v1")
    hard = get_builtin_dataset("hard-distractor-v1")
    assert golden is not None
    assert hard is not None
    assert get_builtin_dataset("non-existent-dataset") is None

    assert golden.name == "黄金评测集 (golden-v1)"
    assert golden.version == "v1"
    assert golden.corpus_dir.parts[-2:] == ("eval", "corpus")
    assert golden.questions_path.parts[-2:] == ("eval", "questions.json")
    assert golden.kb_name == EVAL_KB_NAME
    assert golden.kb_description == EVAL_KB_DESCRIPTION
    assert golden.format_description(201) == "仓库内置黄金评测集（201 题，跨粒度区间重叠判据）"

    assert hard.version == "v1"
    assert hard.corpus_dir.parts[-2:] == ("eval", "corpus_hard")
    assert hard.questions_path.parts[-2:] == ("eval", "questions_hard.json")
    assert hard.suite_r_cases_path is not None
    assert hard.suite_r_cases_path.parts[-2:] == ("eval", "suite_r_hard.json")
    assert hard.kb_name != ""
    assert hard.kb_description != ""
    assert hard.kb_description != golden.kb_description
    assert "eval:" not in hard.kb_name
    assert "hard-distractor" not in hard.kb_description.lower()


def test_list_builtin_datasets_filters_unavailable_assets_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """only_available=True 仅暴露磁盘上语料与题库均已就绪的内置评测集。"""
    import app.eval.registry as reg_mod

    ready_corpus = tmp_path / "corpus_ready"
    ready_corpus.mkdir()
    ready_questions = tmp_path / "questions_ready.json"
    ready_questions.write_text('{"k": 5, "questions": []}', encoding="utf-8")

    missing_corpus = tmp_path / "corpus_missing"
    missing_questions = tmp_path / "questions_missing.json"

    fake_registry = {
        "ready-v1": BuiltinDatasetSpec(
            dataset_id="ready-v1",
            name="就绪集 (ready-v1)",
            version="v1",
            corpus_dir=ready_corpus,
            questions_path=ready_questions,
            kb_name="知识库A",
            kb_description="中性描述A",
        ),
        "pending-v1": BuiltinDatasetSpec(
            dataset_id="pending-v1",
            name="待建集 (pending-v1)",
            version="v1",
            corpus_dir=missing_corpus,
            questions_path=missing_questions,
            kb_name="知识库B",
            kb_description="中性描述B",
        ),
    }
    monkeypatch.setattr(reg_mod, "BUILTIN_DATASETS", fake_registry)

    all_specs = list_builtin_datasets(only_available=False)
    avail_specs = list_builtin_datasets(only_available=True)
    assert [s.dataset_id for s in all_specs] == ["ready-v1", "pending-v1"]
    assert [s.dataset_id for s in avail_specs] == ["ready-v1"]


def test_resolve_corpus_dir_routes_builtin_custom_snapshot_and_fallback(tmp_path: Path) -> None:
    """resolve_corpus_dir 优先匹配内置注册表，其次读取 config_snapshot，最后平稳回落至 golden-v1。"""
    golden = get_builtin_dataset("golden-v1")
    hard = get_builtin_dataset("hard-distractor-v1")
    assert golden is not None and hard is not None

    assert resolve_corpus_dir("golden-v1") == golden.corpus_dir
    assert resolve_corpus_dir("hard-distractor-v1") == hard.corpus_dir

    # 自定义数据集可通过 config_snapshot.corpus_ref 指向内置语料或显式路径
    assert (
        resolve_corpus_dir("custom-1", config_snapshot={"corpus_ref": "hard-distractor-v1"})
        == hard.corpus_dir
    )
    custom_dir = tmp_path / "custom_corpus"
    custom_dir.mkdir()
    assert (
        resolve_corpus_dir("custom-2", config_snapshot={"corpus_dir": str(custom_dir)})
        == custom_dir
    )

    # 未指定任何语料来源的自定义数据集回落至 golden-v1
    assert resolve_corpus_dir("custom-legacy", config_snapshot={}) == golden.corpus_dir
    assert resolve_corpus_dir("custom-legacy") == golden.corpus_dir


@pytest.mark.asyncio
async def test_prepare_eval_scope_uses_dataset_specific_neutral_kb_profile() -> None:
    """prepare_eval_scope 按 dataset_id 写入对应注册表的中性业务域知识库名与描述。"""
    backend = _FakeIsolationBackend()
    corpus = {"doc_a": "# 标题\n正文内容\n"}

    hard_scope = build_eval_scope("hard-distractor-v1", "structure", tenant_id="dev-eval-tenant")
    await prepare_eval_scope(backend, hard_scope, corpus, rebuild=False)

    expected_name, expected_desc = resolve_kb_profile("hard-distractor-v1")
    kb = backend.kbs[hard_scope.kb_id]
    assert kb.name == expected_name
    assert kb.description == expected_desc
    assert kb.description != EVAL_KB_DESCRIPTION


def test_cli_resolves_paths_from_registry_by_dataset_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI validate / estimate / run-suite-r 在仅传 --dataset-id 时通过注册表自动解析语料与题库路径。"""
    import json

    import app.eval.registry as reg_mod
    from app.eval import cli

    corpus_dir = tmp_path / "corpus_hard"
    corpus_dir.mkdir()
    (corpus_dir / "doc1.txt").write_text("高干扰多格式样本文档内容。\n", encoding="utf-8")

    questions_path = tmp_path / "questions_hard.json"
    questions_path.write_text(
        json.dumps(
            {
                "k": 5,
                "questions": [
                    {
                        "id": "hq1",
                        "type": "sequential_multihop",
                        "slice": "sequential_multihop",
                        "query": "样本内容是什么？",
                        "relevant": [{"document": "doc1", "start": 0, "end": 12}],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    suite_r_path = tmp_path / "suite_r_hard.json"
    suite_r_path.write_text(
        json.dumps(
            {
                "questions": [
                    {
                        "id": "sr1",
                        "query": "核验样本内容",
                        "answer_points": ["高干扰多格式样本文档内容"],
                        "expected_documents": ["doc1"],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    hard_spec = BuiltinDatasetSpec(
        dataset_id="hard-distractor-v1",
        name="高干扰多格式评测集 (hard-distractor-v1)",
        version="v1",
        corpus_dir=corpus_dir,
        questions_path=questions_path,
        kb_name="企业综合产品、制度与技术运维知识库",
        kb_description="中性企业知识库描述",
        suite_r_cases_path=suite_r_path,
    )
    monkeypatch.setattr(
        reg_mod,
        "BUILTIN_DATASETS",
        {**dict(reg_mod.BUILTIN_DATASETS), "hard-distractor-v1": hard_spec},
    )

    assert cli.main(["validate", "--dataset-id", "hard-distractor-v1"]) == 0
    assert cli.main(["estimate", "--dataset-id", "hard-distractor-v1", "--select", "stage1"]) == 0
    assert (
        cli.main(
            [
                "run-suite-r",
                "--dataset-id",
                "hard-distractor-v1",
                "--conditions",
                "A",
                "--output-dir",
                str(tmp_path / "sr_out"),
                "--dry-run",
            ]
        )
        == 0
    )
