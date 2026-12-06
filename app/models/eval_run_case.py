"""标准阶梯评测逐题明细表 ``eval_run_cases``（ADR-0012）。

遵循仓库零外键约定（``git grep ForeignKey -- app migrations`` 为空）：``run_id`` 为裸字符串列，
删跑批或单阶段重跑时由仓储层在同一事务内显式删除对应明细行。
严禁在 ``detail_json`` 中存储语料或切片原文（``excerpt`` / ``preview``），原文统一在 L2 读时动态截取。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, now


class EvalRunCase(Base):
    """标准阶梯评测（含 Suite R）单次跑批、单阶段、单题的轻量指标列与结构化明细载荷。"""

    __tablename__ = "eval_run_cases"
    __table_args__ = (
        Index("ix_eval_run_cases_run_stage_order", "run_id", "stage", "case_order"),
        Index("ix_eval_run_cases_run_case", "run_id", "case_id"),
        Index("ix_eval_run_cases_run_stage_type", "run_id", "stage", "type"),
        Index("ix_eval_run_cases_run_stage_rr", "run_id", "stage", "reciprocal_rank"),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    stage: Mapped[str] = mapped_column(String(32), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    case_order: Mapped[int] = mapped_column(Integer, default=0)
    query: Mapped[str] = mapped_column(Text, default="")
    type: Mapped[str] = mapped_column(String(64), default="")
    slice: Mapped[str] = mapped_column(String(64), default="")
    k: Mapped[int] = mapped_column(Integer, default=5)
    hit_at_1: Mapped[float | None] = mapped_column(Float, nullable=True)
    hit_at_k: Mapped[float | None] = mapped_column(Float, nullable=True)
    full_hit_at_k: Mapped[float | None] = mapped_column(Float, nullable=True)
    reciprocal_rank: Mapped[float | None] = mapped_column(Float, nullable=True)
    recall_at_k: Mapped[float | None] = mapped_column(Float, nullable=True)
    ndcg_at_k: Mapped[float | None] = mapped_column(Float, nullable=True)
    delivered_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    trap_at_1: Mapped[bool] = mapped_column(Boolean, default=False)
    trap_in_top_k: Mapped[bool] = mapped_column(Boolean, default=False)
    degraded: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
