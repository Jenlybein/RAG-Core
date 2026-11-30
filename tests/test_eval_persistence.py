"""评测持久化模型与迁移自检（#231）。"""

from __future__ import annotations

from app.db.base import Base
import app.models as models


def test_eval_models_registered_in_metadata() -> None:
    """EvalDataset 与 EvalRun 必须注册在 Base.metadata 与 app.models.__all__ 中。"""

    assert "EvalDataset" in models.__all__
    assert "EvalRun" in models.__all__
    assert "eval_datasets" in Base.metadata.tables
    assert "eval_runs" in Base.metadata.tables

    ds_cols = set(Base.metadata.tables["eval_datasets"].columns.keys())
    assert {
        "id",
        "name",
        "version",
        "description",
        "k",
        "question_count",
        "corpus_hash",
        "payload_json",
        "validation_stats",
        "source",
        "created_by",
        "created_at",
        "updated_at",
    }.issubset(ds_cols)

    run_cols = set(Base.metadata.tables["eval_runs"].columns.keys())
    assert {
        "id",
        "dataset_id",
        "run_type",
        "stages",
        "status",
        "config_snapshot",
        "comparability_key",
        "budget_estimate",
        "progress",
        "summary_metrics",
        "artifact_path",
        "is_baseline",
        "error",
        "created_by",
        "created_at",
        "started_at",
        "finished_at",
    }.issubset(run_cols)
