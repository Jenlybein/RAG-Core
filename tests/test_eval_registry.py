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

    assert hard.version == "v3"
    assert "114" in hard.format_description(137)
    assert "137 题" in hard.format_description(137)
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
    """resolve_corpus_dir 优先匹配内置注册表，其次仅允许 eval/ 边界内路径，最后平稳回落至 golden-v1。"""
    from app.services.eval_manifest import REPO_ROOT

    golden = get_builtin_dataset("golden-v1")
    hard = get_builtin_dataset("hard-distractor-v1")
    assert golden is not None and hard is not None

    assert resolve_corpus_dir("golden-v1") == golden.corpus_dir
    assert resolve_corpus_dir("hard-distractor-v1") == hard.corpus_dir

    # 自定义数据集可通过 config_snapshot.corpus_ref 指向内置语料或 eval/ 内合法路径
    assert (
        resolve_corpus_dir("custom-1", config_snapshot={"corpus_ref": "hard-distractor-v1"})
        == hard.corpus_dir
    )
    eval_sub = (REPO_ROOT / "eval" / "corpus_hard").resolve()
    assert (
        resolve_corpus_dir("custom-2", config_snapshot={"corpus_dir": "eval/corpus_hard"})
        == eval_sub
    )
    assert (
        resolve_corpus_dir("custom-3", validation_stats={"corpus_ref": str(eval_sub)}) == eval_sub
    )

    # 越界路径（目录穿越、绝对路径逃逸、未知外部引用）必须拒绝
    for bad_ref in (
        "../app",
        "eval/../../etc/passwd",
        "/etc",
        str(tmp_path / "outside_corpus"),
        "unknown-outside-id",
    ):
        with pytest.raises(ValueError):
            resolve_corpus_dir("custom-bad", config_snapshot={"corpus_ref": bad_ref})
        with pytest.raises(ValueError):
            resolve_corpus_dir("custom-bad", validation_stats={"corpus_dir": bad_ref})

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


def test_cli_resolve_paths_suite_r_fallback_and_freeze_default_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Suite R 针对无 suite_r_cases_path 的内置集（golden-v1）配对 refs 题库与 refs 语料；freeze-hard-assets 默认锚定 REPO_ROOT。"""
    from app.eval import cli
    from app.eval.integrity import HARD_ASSETS_MANIFEST_REL
    from app.services.eval_manifest import REPO_ROOT

    q_path, c_dir = cli._resolve_cli_paths("golden-v1", None, None, suite_r=True)
    assert q_path == cli.DEFAULT_REFS_QUESTIONS_PATH
    assert c_dir == cli.DEFAULT_REFS_CORPUS_DIR

    # 切到其他 cwd 运行 freeze-hard-assets --write 时，目标路径仍锚定 REPO_ROOT 而非 Path.cwd()
    fake_root = tmp_path / "fake_repo"
    (fake_root / "eval" / "corpus_hard").mkdir(parents=True)
    (fake_root / "eval" / "corpus_hard" / "a.md").write_text("# A\n", encoding="utf-8")
    (fake_root / "eval" / "questions_hard.json").write_text(
        '{"k":5,"questions":[]}\n', encoding="utf-8"
    )
    (fake_root / "eval" / "suite_r_hard.json").write_text('{"questions":[]}\n', encoding="utf-8")

    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)
    monkeypatch.setattr(cli, "REPO_ROOT", fake_root, raising=False)
    monkeypatch.setattr(
        cli,
        "render_hard_assets_manifest",
        lambda *, root=None: {"files": {"eval/corpus_hard/a.md": "abc"}},
    )

    rc = cli.main(["freeze-hard-assets", "--write"])
    assert rc == 0
    assert (fake_root / HARD_ASSETS_MANIFEST_REL).is_file()
    assert not (other_cwd / HARD_ASSETS_MANIFEST_REL).exists()
    assert REPO_ROOT.is_dir()


def test_cli_run_suite_r_wires_runtime_only_when_not_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run-suite-r 真实模式调用 _wire_eval_runtime()，--dry-run 保持零运行时/DB 依赖。"""
    import json

    from app.eval import cli
    from app.eval.suite_r import SuiteRRunResult, SuiteRSummary, CitationTraceabilitySummary

    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    (corpus_dir / "doc1.md").write_text("# 标题\n\n## 1. 节\n正文内容。\n", encoding="utf-8")
    q_path = tmp_path / "sr.json"
    q_path.write_text(
        json.dumps(
            {
                "questions": [
                    {
                        "id": "sr1",
                        "query": "测试",
                        "answer_points": ["正文内容"],
                        "expected_documents": ["doc1"],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    wire_calls = 0

    def _fake_wire() -> None:
        nonlocal wire_calls
        wire_calls += 1

    async def _fake_run_suite_r(cases, corpus, **kwargs):
        return SuiteRRunResult(
            suite="suite_r",
            dataset_id=kwargs["dataset_id"],
            conditions=tuple(kwargs["conditions"]),
            summary=SuiteRSummary(
                false_gap_rate=0.0,
                gap_detection_rate=None,
                noise_robustness_rate=None,
                unknown_rate=0.0,
                invalid_rate=0.0,
                citation_traceability_rate=None,
                gap_appearance_rate=None,
                intercept_rate=None,
                by_condition={},
                citation_traceability=CitationTraceabilitySummary(0, 0, None, ()),
            ),
            operational={"p50_ms": 1.0, "model_calls": {"llm": 0}, "estimated_cost_usd": 0.0},
            environment={},
            report_markdown="# ok",
            output_dir=kwargs.get("output_dir"),
        )

    from contextlib import asynccontextmanager

    from app.db import session_factory as sf_mod

    class _FakeCLISession:
        def add(self, _obj: object) -> None:
            return None

        async def execute(self, _stmt: object) -> None:
            return None

        async def commit(self) -> None:
            return None

    @asynccontextmanager
    async def _fake_session():
        yield _FakeCLISession()

    monkeypatch.setattr(sf_mod, "async_session_factory", lambda: _fake_session)
    monkeypatch.setattr(cli, "_wire_eval_runtime", _fake_wire)
    monkeypatch.setattr(cli, "run_suite_r", _fake_run_suite_r)

    rc_dry = cli.main(
        [
            "run-suite-r",
            "--questions",
            str(q_path),
            "--corpus",
            str(corpus_dir),
            "--conditions",
            "A",
            "--output-dir",
            str(tmp_path / "dry"),
            "--dry-run",
        ]
    )
    assert rc_dry == 0
    assert wire_calls == 0

    rc_live = cli.main(
        [
            "run-suite-r",
            "--questions",
            str(q_path),
            "--corpus",
            str(corpus_dir),
            "--conditions",
            "A",
            "--output-dir",
            str(tmp_path / "live"),
        ]
    )
    assert rc_live == 0
    assert wire_calls == 1


def test_load_dataset_accepts_preloaded_corpus_and_supports_htm_extension(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """load_dataset 支持传入预加载 corpus 避免重复解析；SUPPORTED_CORPUS_EXTENSIONS 包含 .htm。"""
    import json

    import app.eval.dataset as ds_mod

    assert ".htm" in ds_mod.SUPPORTED_CORPUS_EXTENSIONS

    corpus_dir = tmp_path / "c"
    corpus_dir.mkdir()
    (corpus_dir / "page.htm").write_text(
        "<html><body><h1>标题</h1><p>正文内容。</p></body></html>",
        encoding="utf-8",
    )
    loaded_corpus = ds_mod.load_corpus(corpus_dir)
    assert "page" in loaded_corpus

    q_path = tmp_path / "q.json"
    q_path.write_text(
        json.dumps(
            {
                "k": 5,
                "questions": [
                    {
                        "id": "q1",
                        "type": "fact",
                        "query": "正文是什么？",
                        "relevant": [
                            {"document": "page", "start": 0, "end": len(loaded_corpus["page"])}
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def _forbid_reload(_dir: Path) -> dict[str, str]:
        raise AssertionError("传入预加载 corpus 时不应再次调用 load_corpus")

    monkeypatch.setattr(ds_mod, "load_corpus", _forbid_reload)
    dataset = ds_mod.load_dataset(q_path, corpus=loaded_corpus)
    assert len(dataset.questions) == 1
    assert dataset.corpus_hash == ds_mod.compute_corpus_hash(loaded_corpus)
