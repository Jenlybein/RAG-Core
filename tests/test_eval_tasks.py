"""Hatchet 原生异步阶梯评测任务与投递缝离线单测（#231 / #296）。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from app import hatchet_app
from app.models.eval_dataset import EvalDataset as EvalDatasetModel
from app.models.eval_run import EvalRun
from app.tasks import eval_tasks
from app.tasks.eval_tasks import EvalRunInput, execute_eval_run, run_eval_task


class _ScalarResult:
    def __init__(self, item: Any) -> None:
        self._item = item

    def scalar_one_or_none(self) -> Any:
        return self._item


class _FakeAsyncSession:
    def __init__(self, objects: dict[tuple[type[Any], str], Any]) -> None:
        self._objects = objects
        self.commits = 0

    async def __aenter__(self) -> _FakeAsyncSession:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None

    async def get(self, model: type[Any], pk: str) -> Any:
        return self._objects.get((model, pk))

    async def commit(self) -> None:
        self.commits += 1


def test_eval_task_is_registered_as_hatchet_task_with_no_retries() -> None:
    assert ("app.tasks.eval_tasks", "run_eval_task") in hatchet_app.TASK_SPECS
    collected = hatchet_app.collect_workflows([("app.tasks.eval_tasks", "run_eval_task")])
    assert collected == [run_eval_task]
    assert run_eval_task.name == "run-eval"
    assert run_eval_task.input_validator_type is EvalRunInput
    assert run_eval_task._task._retries == 0
    assert run_eval_task._task._execution_timeout >= timedelta(hours=1)

    source = Path(eval_tasks.__file__).read_text(encoding="utf-8")
    assert "celery_app" not in source
    assert "run_in_worker_loop" not in source


@pytest.mark.asyncio
async def test_run_eval_task_executes_natively_async_via_hatchet_mock_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.providers import llm as llm_provider
    from app.services import model_config_service, runtime_settings

    events: list[tuple[str, Any]] = []

    def _fake_overrides() -> None:
        events.append(("overrides", True))

    def _fake_set_resolver(resolver: Any) -> None:
        events.append(("resolver", resolver is model_config_service.role_endpoint))

    async def _fake_execute(*, run_id: str, resume: bool = False) -> dict[str, Any]:
        events.append(("execute", (run_id, resume)))
        return {"status": "ok", "run_id": run_id}

    monkeypatch.setattr(runtime_settings, "ensure_runtime_overrides", _fake_overrides)
    monkeypatch.setattr(llm_provider, "set_role_resolver", _fake_set_resolver)
    monkeypatch.setattr(eval_tasks, "execute_eval_run", _fake_execute)

    result = await run_eval_task.aio_mock_run(EvalRunInput(run_id="run-hatchet-1", resume=True))

    assert result == {"status": "ok", "run_id": "run-hatchet-1"}
    assert events == [
        ("overrides", True),
        ("resolver", True),
        ("execute", ("run-hatchet-1", True)),
    ]


@pytest.mark.asyncio
async def test_execute_eval_run_updates_progress_and_summary(tmp_path: Path) -> None:
    corpus = {"doc1": "# 标题\n\n退款将在 3 个工作日内原路退回。\n"}
    dataset_row = EvalDatasetModel(
        id="ds-1",
        name="测试集",
        version="v1",
        k=5,
        question_count=1,
        corpus_hash="abc123",
        payload_json={
            "k": 5,
            "questions": [
                {
                    "id": "q1",
                    "type": "fact",
                    "query": "退款几天到账？",
                    "relevant": [{"document": "doc1", "start": 0, "end": len(corpus["doc1"])}],
                }
            ],
        },
        source="custom",
    )
    run_row = EvalRun(
        id="run-1",
        dataset_id="ds-1",
        run_type="ladder",
        stages=["stage0", "stage1"],
        status="queued",
        config_snapshot={"top_k": 5, "min_overlap": 0.3, "rebuild": False},
        comparability_key={"dataset_id": "ds-1", "corpus_hash": "abc123", "k": 5},
    )
    session = _FakeAsyncSession(
        {
            (EvalDatasetModel, "ds-1"): dataset_row,
            (EvalRun, "run-1"): run_row,
        }
    )

    from app.eval.isolation import eval_document_id

    doc1_size = eval_document_id("ds-1", "size", "doc1")
    doc1_struct = eval_document_id("ds-1", "structure", "doc1")

    class _FakeIsolation:
        async def get_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any] | None:
            return None

        async def delete_scope_data(self, tenant_id: str, kb_id: str) -> dict[str, int]:
            return {}

        async def ensure_kb(self, **_kwargs: Any) -> None:
            return None

        async def list_ready_doc_ids(self, tenant_id: str, kb_id: str) -> set[str]:
            return {doc1_size, doc1_struct}

        async def upsert_queued_document(self, **_kwargs: Any) -> None:
            return None

        async def index_document(self, **_kwargs: Any) -> int:
            return 1

    async def _fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        index_name = str(kwargs.get("index_name") or "")
        doc_id = doc1_size if "size" in index_name else doc1_struct
        return {
            "metadata": {"retrieval": {"degraded": False}},
            "retrieved_chunks": [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "chunk_type": "text",
                    "text": corpus["doc1"],
                    "start_offset": 0,
                    "end_offset": len(corpus["doc1"]),
                    "heading_path": "标题",
                }
            ],
        }

    result = await execute_eval_run(
        "run-1",
        session_factory=lambda: session,
        isolation_backend=_FakeIsolation(),
        retrieve_fn=_fake_retrieve,
        corpus=corpus,
        output_root=tmp_path,
    )

    assert result["status"] == "ok"
    assert run_row.status == "ok"
    assert run_row.progress == {"done": 2, "total": 2, "current_stage": None}
    assert run_row.summary_metrics is not None
    assert len(run_row.summary_metrics["stages_detail"]) == 2
    assert run_row.summary_metrics["stages_detail"][0]["summary"]["ranking"]["hit_at_1"] == 1.0
    assert not (tmp_path / "run-1" / "ladder_summary.json").exists()
    assert run_row.artifact_path is None
    assert session.commits >= 2


@pytest.mark.asyncio
async def test_execute_eval_run_supports_suite_r(tmp_path: Path) -> None:
    corpus = {
        "doc1": "# 标题\n\n## 1. 条款\n\n退款将在 3 个工作日内原路退回。\n\n## 2. 时效\n\n到账后发送短信通知。\n"
    }
    dataset_row = EvalDatasetModel(
        id="ds-sr",
        name="Suite R 测试集",
        version="v1",
        k=5,
        question_count=1,
        corpus_hash="sr123",
        payload_json={
            "k": 5,
            "questions": [
                {
                    "id": "sr-q1",
                    "type": "coverage",
                    "query": "退款规则",
                    "relevant": [{"document": "doc1", "start": 0, "end": len(corpus["doc1"])}],
                    "answer_points": ["3 个工作日退回", "发送短信通知"],
                }
            ],
        },
        source="custom",
    )
    run_row = EvalRun(
        id="run-sr-1",
        dataset_id="ds-sr",
        run_type="suite_r",
        stages=["A", "B"],
        status="queued",
        config_snapshot={"conditions": ["A", "B"], "dry_run": True},
        comparability_key={
            "dataset_id": "ds-sr",
            "corpus_hash": "sr123",
            "scoring_criterion": "suite_r",
        },
    )
    session = _FakeAsyncSession(
        {
            (EvalDatasetModel, "ds-sr"): dataset_row,
            (EvalRun, "run-sr-1"): run_row,
        }
    )

    result = await execute_eval_run(
        "run-sr-1",
        session_factory=lambda: session,
        corpus=corpus,
        output_root=tmp_path,
    )

    assert result["status"] == "ok"
    assert run_row.status == "ok"
    assert run_row.summary_metrics is not None
    assert run_row.summary_metrics["suite"] == "suite_r"
    assert "false_gap_rate" in run_row.summary_metrics["summary"]
    assert (tmp_path / "run-sr-1" / "results.json").is_file()
    assert (tmp_path / "run-sr-1" / "report.md").is_file()


def test_score_summary_from_dict_reads_new_fields_and_keeps_legacy_compatibility() -> None:
    """_score_summary_from_dict 完整读取 ndcg_at_k、by_slice、full_hit_per_1k_tokens，同时兼容旧版 JSON。"""
    from app.tasks.eval_tasks import _score_summary_from_dict

    new_payload = {
        "count": 10,
        "total_cases": 12,
        "k": 5,
        "ranking": {
            "hit_at_1": 0.7,
            "hit_at_5": 0.9,
            "full_hit_at_5": 0.8,
            "mrr": 0.78,
            "recall_at_5": 0.85,
            "ndcg_at_5": 0.82,
        },
        "set_gate": {
            "cp_at_5": 0.25,
            "cr_at_5": 0.85,
        },
        "delivered_volume": {
            "avg_delivered_chars": 1500.0,
            "avg_delivered_tokens": 500.0,
            "full_hit_per_1k_tokens": 1.6,
        },
        "by_type": {"exact_code": {"count": 5, "ndcg_at_k": 0.9}},
        "by_slice": {"core_regression": {"count": 5, "ndcg_at_k": 0.9}},
    }
    parsed = _score_summary_from_dict(new_payload)
    assert parsed.ndcg_at_k == pytest.approx(0.82)
    assert parsed.full_hit_per_1k_tokens == pytest.approx(1.6)
    assert parsed.by_slice == {"core_regression": {"count": 5, "ndcg_at_k": 0.9}}

    legacy_payload = {
        "count": 10,
        "total_cases": 10,
        "k": 5,
        "ranking": {
            "hit_at_1": 0.6,
            "hit_at_5": 0.8,
            "mrr": 0.7,
            "recall_at_5": 0.75,
        },
        "set_gate": {"cp_at_5": 0.2, "cr_at_5": 0.75},
        "delivered_volume": {
            "avg_delivered_chars": 1200.0,
            "avg_delivered_tokens": 400.0,
        },
        "by_type": {},
    }
    legacy = _score_summary_from_dict(legacy_payload)
    assert legacy.ndcg_at_k is None
    assert legacy.full_hit_per_1k_tokens is None
    assert legacy.by_slice == {}
    assert legacy.intent_gate_report == {}


@pytest.mark.asyncio
async def test_execute_eval_run_routes_corpus_by_registry_dataset_id_and_preserves_intent_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """execute_eval_run 按 dataset_id 自动路由多格式内置语料目录与隔离空间，且 _score_summary_from_dict 保留 intent_gate_report。"""
    import app.eval.registry as reg_mod
    from app.eval.dataset import compute_corpus_hash, load_corpus
    from app.eval.isolation import eval_document_id
    from app.eval.registry import BuiltinDatasetSpec
    from app.tasks.eval_tasks import _score_summary_from_dict

    hard_corpus_dir = tmp_path / "corpus_hard"
    hard_corpus_dir.mkdir()
    (hard_corpus_dir / "doc_html.html").write_text(
        "<html><body><h1>路由验证</h1><p>多格式高干扰语料正文。</p></body></html>",
        encoding="utf-8",
    )
    parsed_corpus = load_corpus(hard_corpus_dir)
    c_hash = compute_corpus_hash(parsed_corpus)

    hard_spec = BuiltinDatasetSpec(
        dataset_id="hard-distractor-v1",
        name="高干扰多格式评测集 (hard-distractor-v1)",
        version="v1",
        corpus_dir=hard_corpus_dir,
        questions_path=tmp_path / "questions_hard.json",
        kb_name="企业综合产品、制度与技术运维知识库",
        kb_description="中性企业知识库描述",
    )
    monkeypatch.setattr(
        reg_mod,
        "BUILTIN_DATASETS",
        {**dict(reg_mod.BUILTIN_DATASETS), "hard-distractor-v1": hard_spec},
    )

    doc_text = parsed_corpus["doc_html"]
    dataset_row = EvalDatasetModel(
        id="hard-distractor-v1",
        name=hard_spec.name,
        version="v1",
        k=5,
        question_count=1,
        corpus_hash=c_hash,
        payload_json={
            "k": 5,
            "questions": [
                {
                    "id": "hq1",
                    "type": "sequential_multihop",
                    "slice": "sequential_multihop",
                    "query": "路由验证正文是什么？",
                    "relevant": [{"document": "doc_html", "start": 0, "end": len(doc_text)}],
                }
            ],
        },
        source="builtin",
    )
    run_row = EvalRun(
        id="run-hard-1",
        dataset_id="hard-distractor-v1",
        run_type="stage",
        stages=["stage1"],
        status="queued",
        config_snapshot={"top_k": 5, "min_overlap": 0.3, "rebuild": False},
        comparability_key={"dataset_id": "hard-distractor-v1", "corpus_hash": c_hash, "k": 5},
    )
    session = _FakeAsyncSession(
        {
            (EvalDatasetModel, "hard-distractor-v1"): dataset_row,
            (EvalRun, "run-hard-1"): run_row,
        }
    )

    doc_id = eval_document_id("hard-distractor-v1", "structure", "doc_html")
    observed_index_names: list[str] = []

    class _FakeIsolation:
        async def get_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any] | None:
            return None

        async def delete_scope_data(self, tenant_id: str, kb_id: str) -> dict[str, int]:
            return {}

        async def ensure_kb(self, **_kwargs: Any) -> None:
            return None

        async def list_ready_doc_ids(self, tenant_id: str, kb_id: str) -> set[str]:
            return {doc_id}

        async def upsert_queued_document(self, **_kwargs: Any) -> None:
            return None

        async def index_document(self, **_kwargs: Any) -> int:
            return 1

        async def index_exists(self, index_name: str) -> bool:
            return True

        async def delete_index(self, index_name: str) -> str:
            return "absent"

    async def _fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        observed_index_names.append(str(kwargs.get("index_name") or ""))
        return {
            "metadata": {"retrieval": {"degraded": False}},
            "retrieved_chunks": [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "chunk_type": "text",
                    "content": doc_text,
                    "heading_path": "路由验证",
                }
            ],
        }

    # 不显式传 corpus，验证 execute_eval_run 自动通过 registry 路由到 hard_corpus_dir 并解析 .html
    result = await execute_eval_run(
        "run-hard-1",
        session_factory=lambda: session,
        isolation_backend=_FakeIsolation(),
        retrieve_fn=_fake_retrieve,
        output_root=tmp_path / "runs",
    )
    assert result["status"] == "ok"
    assert observed_index_names == ["rag_chunks_eval_hard-distractor-v1_structure"]
    assert run_row.summary_metrics is not None
    stage_summary = run_row.summary_metrics["stages_detail"][0]["summary"]
    assert stage_summary["ranking"]["hit_at_1"] == 1.0
    assert "intent_gate_report" in stage_summary

    restored = _score_summary_from_dict(
        {
            **stage_summary,
            "intent_gate_report": {
                "no_content_total": 4,
                "no_content_blocked": 3,
                "no_content_block_rate": 0.75,
                "valid_total": 10,
                "valid_false_refusal": 0,
                "valid_false_refusal_rate": 0.0,
            },
        }
    )
    assert restored.intent_gate_report["no_content_block_rate"] == pytest.approx(0.75)


@pytest.mark.asyncio
async def test_execute_eval_run_suite_r_initializes_progress_total_from_suite_r_cases_and_conditions(
    tmp_path: Path,
) -> None:
    """execute_eval_run 执行 hard-distractor-v1 Suite R 时，初始 RUNNING 进度总步数为 25 × len(conditions) = 75。"""
    dataset_row = EvalDatasetModel(
        id="hard-distractor-v1",
        name="高干扰多格式评测集 (hard-distractor-v1)",
        version="v2",
        k=5,
        question_count=130,
        corpus_hash="7b882d708525",
        payload_json={"k": 5, "questions": []},
        source="builtin",
    )
    run_row = EvalRun(
        id="run-hard-sr-progress",
        dataset_id="hard-distractor-v1",
        run_type="suite_r",
        stages=["A", "B", "C"],
        status="queued",
        config_snapshot={"conditions": ["A", "B", "C"], "dry_run": True},
        comparability_key={
            "dataset_id": "hard-distractor-v1",
            "corpus_hash": "7b882d708525",
            "scoring_criterion": "suite_r",
        },
    )

    observed_progress: list[dict[str, Any]] = []

    class _TrackingSession(_FakeAsyncSession):
        async def commit(self) -> None:
            await super().commit()
            if isinstance(run_row.progress, dict):
                observed_progress.append(dict(run_row.progress))

    session = _TrackingSession(
        {
            (EvalDatasetModel, "hard-distractor-v1"): dataset_row,
            (EvalRun, "run-hard-sr-progress"): run_row,
        }
    )

    result = await execute_eval_run(
        "run-hard-sr-progress",
        session_factory=lambda: session,
        output_root=tmp_path / "sr_runs",
    )
    assert result["status"] == "ok"
    assert observed_progress[0]["total"] == 75
    assert observed_progress[-1]["done"] == 75
    assert observed_progress[-1]["total"] == 75


@pytest.mark.asyncio
async def test_execute_eval_run_supports_stage7_with_research_fn_and_resume_cache(
    tmp_path: Path,
) -> None:
    """execute_eval_run 支持 stage7（注入 research_fn），持久化 research_metrics，并可在续跑时从磁盘恢复。"""
    from app.eval.isolation import eval_document_id
    from app.tasks.eval_tasks import _load_completed_stage_result

    doc_text = "# 规则手册\n\n## 1. 退款时效\n\n退款将在 3 个工作日内原路退回。\n"
    corpus = {"doc1": doc_text}
    dataset_row = EvalDatasetModel(
        id="ds-s7",
        name="Stage 7 测试集",
        version="v1",
        k=5,
        question_count=1,
        corpus_hash="hashs7",
        payload_json={
            "k": 5,
            "questions": [
                {
                    "id": "q1",
                    "type": "sequential_multihop",
                    "slice": "sequential_multihop",
                    "query": "退款几天到账？",
                    "relevant": [
                        {
                            "document": "doc1",
                            "start": doc_text.index("## 1. 退款时效"),
                            "end": len(doc_text.rstrip()),
                        }
                    ],
                }
            ],
        },
        source="custom",
    )
    run_row = EvalRun(
        id="run-s7-1",
        dataset_id="ds-s7",
        run_type="stage",
        stages=["stage7"],
        status="queued",
        config_snapshot={"top_k": 5, "min_overlap": 0.3, "rebuild": False},
        comparability_key={"dataset_id": "ds-s7", "corpus_hash": "hashs7", "k": 5},
    )
    session = _FakeAsyncSession(
        {
            (EvalDatasetModel, "ds-s7"): dataset_row,
            (EvalRun, "run-s7-1"): run_row,
        }
    )

    doc_id = eval_document_id("ds-s7", "structure", "doc1")

    class _FakeIsolation:
        async def get_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any] | None:
            return None

        async def delete_scope_data(self, tenant_id: str, kb_id: str) -> dict[str, int]:
            return {}

        async def ensure_kb(self, **_kwargs: Any) -> None:
            return None

        async def list_ready_doc_ids(self, tenant_id: str, kb_id: str) -> set[str]:
            return {doc_id}

        async def upsert_queued_document(self, **_kwargs: Any) -> None:
            return None

        async def index_document(self, **_kwargs: Any) -> int:
            return 1

    async def _fake_research(**kwargs: Any) -> dict[str, Any]:
        on_rerank = kwargs.get("on_rerank")
        if on_rerank is not None:
            on_rerank()
        return {
            "query": kwargs["query"],
            "kb_ids": kwargs["kb_ids"],
            "answer": "退款将在 3 个工作日内原路退回（E1）",
            "citations": [
                {
                    "text": "退款将在 3 个工作日内原路退回",
                    "evidence_ids": ["E1"],
                    "status": "supported",
                }
            ],
            "materials": [
                {
                    "chunk_id": "c1",
                    "document_id": doc_id,
                    "content": "退款将在 3 个工作日内原路退回。",
                    "heading_path": "规则手册 > 1. 退款时效",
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
                "duration_ms": 180,
                "model_calls": 2,
                "stop_reason": "evidence_complete",
                "trace_id": "trace-task-s7",
                "evidence_state": "complete",
                "sub_search_degraded_reasons": [],
            },
        }

    result = await execute_eval_run(
        "run-s7-1",
        session_factory=lambda: session,
        isolation_backend=_FakeIsolation(),
        research_fn=_fake_research,
        corpus=corpus,
        output_root=tmp_path,
    )

    assert result["status"] == "ok"
    assert run_row.summary_metrics is not None
    detail = run_row.summary_metrics["stages_detail"][0]
    assert detail["stage"] == "stage7"
    assert detail["summary"]["ranking"]["hit_at_1"] == 1.0
    assert detail["research_metrics"]["citation_traceability_rate"] == pytest.approx(1.0)
    assert detail["research_metrics"]["answer_accepted_rate"] == pytest.approx(1.0)

    cached = _load_completed_stage_result(
        tmp_path / "run-s7-1" / "stage7", "stage7", dataset_id="ds-s7"
    )
    assert cached is not None
    assert cached.research_metrics is not None
    assert cached.research_metrics["citation_traceability_rate"] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_execute_eval_run_marks_failed_and_stops_stages_on_fatal_abort(
    tmp_path: Path,
) -> None:
    """阶段触发上游致命错熔断时，execute_eval_run 立刻停止剩余阶段并落盘 EvalRunStatus.FAILED。"""
    from app.core.exceptions import AppError, ErrorCode
    from app.eval.isolation import eval_document_id
    from app.models.eval_run import EvalRunStatus

    doc_text = "# 规则\n\n退款需在七日内提交。\n"
    corpus = {"doc1": doc_text}
    dataset_row = EvalDatasetModel(
        id="ds-abort",
        name="熔断测试集",
        version="v1",
        k=5,
        question_count=2,
        corpus_hash="hash-abort",
        payload_json={
            "k": 5,
            "questions": [
                {
                    "id": "q1",
                    "type": "fact",
                    "query": "机密问句-NEVER-IN-ERROR",
                    "relevant": [{"document": "doc1", "start": 0, "end": len(doc_text)}],
                },
                {
                    "id": "q2",
                    "type": "fact",
                    "query": "第二题不应执行",
                    "relevant": [{"document": "doc1", "start": 0, "end": len(doc_text)}],
                },
            ],
        },
        source="custom",
    )
    run_row = EvalRun(
        id="run-abort-ladder",
        dataset_id="ds-abort",
        run_type="ladder",
        stages=["stage5", "stage6"],
        status="queued",
        config_snapshot={"top_k": 5, "min_overlap": 0.3, "rebuild": False},
        comparability_key={"dataset_id": "ds-abort", "corpus_hash": "hash-abort", "k": 5},
    )
    session = _FakeAsyncSession(
        {
            (EvalDatasetModel, "ds-abort"): dataset_row,
            (EvalRun, "run-abort-ladder"): run_row,
        }
    )

    doc_id = eval_document_id("ds-abort", "structure", "doc1")

    class _FakeIsolation:
        async def get_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any] | None:
            return None

        async def delete_scope_data(self, tenant_id: str, kb_id: str) -> dict[str, int]:
            return {}

        async def ensure_kb(self, **_kwargs: Any) -> None:
            return None

        async def list_ready_doc_ids(self, tenant_id: str, kb_id: str) -> set[str]:
            return {doc_id}

        async def upsert_queued_document(self, **_kwargs: Any) -> None:
            return None

        async def index_document(self, **_kwargs: Any) -> int:
            return 1

    calls = 0

    async def _fatal_retrieve(**_kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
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

    result = await execute_eval_run(
        "run-abort-ladder",
        session_factory=lambda: session,
        isolation_backend=_FakeIsolation(),
        retrieve_fn=_fatal_retrieve,
        decompose_fn=_never_decompose,
        corpus=corpus,
        output_root=tmp_path,
    )

    assert calls == 1
    assert result["status"] == EvalRunStatus.FAILED
    assert run_row.status == EvalRunStatus.FAILED
    assert run_row.error is not None
    assert "ark" in run_row.error
    assert "AccountOverdueError" in run_row.error
    assert "机密问句-NEVER-IN-ERROR" not in run_row.error
    assert run_row.summary_metrics is not None
    assert run_row.summary_metrics["aborted"] is True
    assert run_row.summary_metrics["aborted_stage"] == "stage5"
    assert len(run_row.summary_metrics["stages_detail"]) == 1


@pytest.mark.asyncio
async def test_execute_eval_run_suite_r_marks_failed_on_fatal_abort(tmp_path: Path) -> None:
    """Suite R 触发上游致命错熔断时，execute_eval_run 落盘 EvalRunStatus.FAILED 而非 OK。"""
    from app.core.exceptions import AppError, ErrorCode
    from app.models.eval_run import EvalRunStatus

    corpus = {"doc1": "# 标题\n\n## 1. 条款\n\n退款将在 3 个工作日内原路退回。\n"}
    dataset_row = EvalDatasetModel(
        id="ds-sr-abort",
        name="Suite R 熔断集",
        version="v1",
        k=5,
        question_count=2,
        corpus_hash="sr-abort-hash",
        payload_json={
            "k": 5,
            "questions": [
                {
                    "id": "sr-q1",
                    "type": "coverage",
                    "query": "退款规则1",
                    "relevant": [{"document": "doc1", "start": 0, "end": len(corpus["doc1"])}],
                    "answer_points": ["3 个工作日退回"],
                },
                {
                    "id": "sr-q2",
                    "type": "coverage",
                    "query": "退款规则2",
                    "relevant": [{"document": "doc1", "start": 0, "end": len(corpus["doc1"])}],
                    "answer_points": ["3 个工作日退回"],
                },
            ],
        },
        source="custom",
    )
    run_row = EvalRun(
        id="run-sr-abort",
        dataset_id="ds-sr-abort",
        run_type="suite_r",
        stages=["A"],
        status="queued",
        config_snapshot={"conditions": ["A"], "dry_run": False},
        comparability_key={
            "dataset_id": "ds-sr-abort",
            "corpus_hash": "sr-abort-hash",
            "scoring_criterion": "suite_r",
        },
    )
    session = _FakeAsyncSession(
        {
            (EvalDatasetModel, "ds-sr-abort"): dataset_row,
            (EvalRun, "run-sr-abort"): run_row,
        }
    )

    judge_calls = 0

    async def _fatal_judge(_case: Any) -> Any:
        nonlocal judge_calls
        judge_calls += 1
        raise AppError(
            ErrorCode.MODEL_CALL_FAILED,
            data={
                "upstream": {
                    "provider": "dashscope",
                    "capability": "llm",
                    "status_code": 401,
                    "upstream_code": "InvalidApiKey",
                    "retryable": False,
                    "category": "auth",
                }
            },
        )

    result = await execute_eval_run(
        "run-sr-abort",
        session_factory=lambda: session,
        judge_fn=_fatal_judge,
        corpus=corpus,
        output_root=tmp_path,
    )

    assert judge_calls == 1
    assert result["status"] == EvalRunStatus.FAILED
    assert run_row.status == EvalRunStatus.FAILED
    assert run_row.error is not None
    assert "dashscope" in run_row.error
    assert "InvalidApiKey" in run_row.error
    assert run_row.summary_metrics is not None
    assert run_row.summary_metrics["operational"]["aborted"] is True
