"""评测数据集持久化表 ``eval_datasets``（#231）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, now


class EvalDataset(Base):
    """管理员后台导入或固化的评测数据集元信息与题库载荷。"""

    __tablename__ = "eval_datasets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    version: Mapped[str] = mapped_column(String(32), default="v1")
    track: Mapped[str] = mapped_column(String(24), default="standard")
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    k: Mapped[int] = mapped_column(Integer, default=5)
    question_count: Mapped[int] = mapped_column(Integer, default=0)
    corpus_hash: Mapped[str] = mapped_column(String(32), default="")
    dataset_fingerprint: Mapped[str] = mapped_column(String(32), default="")
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    validation_stats: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="custom")
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
