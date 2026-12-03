"""评测跑批记录持久化表 ``eval_runs``（#231）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Boolean, DateTime, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, now


class EvalRunType(StrEnum):
    """评测跑批类型。"""

    STAGE = "stage"
    LADDER = "ladder"
    SUITE_R = "suite_r"


class EvalRunStatus(StrEnum):
    """评测跑批状态。"""

    QUEUED = "queued"
    RUNNING = "running"
    OK = "ok"
    FAILED = "failed"


class EvalRun(Base):
    """单阶段或渐进式阶梯评测的运行状态、配置快照、汇总指标与可比性校验键。"""

    __tablename__ = "eval_runs"
    __table_args__ = (
        Index("ix_eval_runs_dataset_created", "dataset_id", "created_at"),
        Index("ix_eval_runs_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(String(64), index=True)
    run_type: Mapped[str] = mapped_column(String(24))
    stages: Mapped[list[str]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(24), index=True, default=EvalRunStatus.QUEUED)
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    comparability_key: Mapped[dict[str, Any]] = mapped_column(JSONB)
    budget_estimate: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    summary_metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    artifact_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    hatchet_run_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
