"""add hatchet_run_id column to eval_runs for Hatchet-native cancellation (#296)

Revision ID: 0002_eval_hatchet_run_id
Revises: 0001_initial_schema
Create Date: 2026-12-03 19:35:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_eval_hatchet_run_id"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "eval_runs",
        sa.Column("hatchet_run_id", sa.String(length=128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("eval_runs", "hatchet_run_id")
