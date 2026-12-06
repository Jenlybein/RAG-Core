"""RAGAS 语义评测持久化表 ``ragas_eval_runs`` 与 ``ragas_eval_cases``（ADR-0012）。

遵循仓库零外键约定：``ragas_eval_cases.run_id`` 为裸字符串列，删除跑批时在同一事务内显式删除子行。
``detail_json`` 严禁落盘检索切片正文，正文仅在 L2 单题展开时按 ``chunk_id`` 动态回表截取。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, now


class RagasEvalRun(Base):
    """RAGAS 语义评测跑批主表（取代磁盘 ``status.json`` / ``report.md``）。"""

    __tablename__ = "ragas_eval_runs"
    __table_args__ = (
        Index("ix_ragas_eval_runs_created", "created_at"),
        Index("ix_ragas_eval_runs_status_created", "status", "created_at"),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), index=True, default="queued")
    judge_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dataset_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    dataset_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    dataset_fingerprint: Mapped[str | None] = mapped_column(String(32), nullable=True)
    query_variant: Mapped[str | None] = mapped_column(String(128), nullable=True)
    endpoints: Mapped[list[str]] = mapped_column(JSONB, default=list)
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    endpoints_summary: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    report_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class RagasEvalCase(Base):
    """RAGAS 语义评测单次跑批、单接口、单题的轻量指标列与结构化明细载荷。"""

    __tablename__ = "ragas_eval_cases"
    __table_args__ = (
        Index("ix_ragas_eval_cases_run_ep_order", "run_id", "endpoint", "case_order"),
        Index("ix_ragas_eval_cases_run_case", "run_id", "case_id"),
        Index("ix_ragas_eval_cases_run_ep_type", "run_id", "endpoint", "type"),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(32), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    case_order: Mapped[int] = mapped_column(Integer, default=0)
    type: Mapped[str] = mapped_column(String(64), default="")
    question: Mapped[str] = mapped_column(Text, default="")
    cp: Mapped[float | None] = mapped_column(Float, nullable=True)
    cr: Mapped[float | None] = mapped_column(Float, nullable=True)
    faithfulness: Mapped[float | None] = mapped_column(Float, nullable=True)
    answer_relevancy: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
