"""add track and dataset_fingerprint columns to eval_datasets (#311)

Revision ID: 0003_eval_dataset_track_fingerprint
Revises: 0002_eval_hatchet_run_id
Create Date: 2026-12-05 16:25:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_eval_dataset_track_fingerprint"
down_revision: str | None = "0002_eval_hatchet_run_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "eval_datasets",
        sa.Column("track", sa.String(length=24), nullable=False, server_default="standard"),
    )
    op.add_column(
        "eval_datasets",
        sa.Column("dataset_fingerprint", sa.String(length=32), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("eval_datasets", "dataset_fingerprint")
    op.drop_column("eval_datasets", "track")
