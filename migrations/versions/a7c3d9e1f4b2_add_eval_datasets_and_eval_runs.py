"""add eval_datasets and eval_runs tables（新增评测集与评测跑批表 #231）

Revision ID: a7c3d9e1f4b2
Revises: e8b2c47d91f5
Create Date: 2026-11-30
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "a7c3d9e1f4b2"
down_revision: Union[str, None] = "e8b2c47d91f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "eval_datasets",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False, server_default="v1"),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.Column("k", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("question_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("corpus_hash", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("validation_stats", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="custom"),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "eval_runs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("dataset_id", sa.String(length=64), nullable=False),
        sa.Column("run_type", sa.String(length=24), nullable=False),
        sa.Column("stages", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="queued"),
        sa.Column("config_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("comparability_key", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("budget_estimate", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("progress", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("summary_metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("artifact_path", sa.String(length=512), nullable=True),
        sa.Column("is_baseline", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("error", sa.String(length=1024), nullable=True),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_eval_runs_dataset_id", "eval_runs", ["dataset_id"], unique=False)
    op.create_index("ix_eval_runs_status", "eval_runs", ["status"], unique=False)
    op.create_index(
        "ix_eval_runs_dataset_created", "eval_runs", ["dataset_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_eval_runs_status_created", "eval_runs", ["status", "created_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_eval_runs_status_created", table_name="eval_runs")
    op.drop_index("ix_eval_runs_dataset_created", table_name="eval_runs")
    op.drop_index("ix_eval_runs_status", table_name="eval_runs")
    op.drop_index("ix_eval_runs_dataset_id", table_name="eval_runs")
    op.drop_table("eval_runs")
    op.drop_table("eval_datasets")
