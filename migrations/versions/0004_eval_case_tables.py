"""add eval_run_cases, ragas_eval_runs, and ragas_eval_cases tables (ADR-0012)

Revision ID: 0004_eval_case_tables
Revises: 0003_eval_dataset_fingerprint
Create Date: 2026-12-06 13:18:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_eval_case_tables"
down_revision: str | None = "0003_eval_dataset_fingerprint"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "eval_run_cases",
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("stage", sa.String(length=32), nullable=False),
        sa.Column("case_id", sa.String(length=128), nullable=False),
        sa.Column("case_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("query", sa.Text(), nullable=False, server_default=""),
        sa.Column("type", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("slice", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("k", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("hit_at_1", sa.Float(), nullable=True),
        sa.Column("hit_at_k", sa.Float(), nullable=True),
        sa.Column("full_hit_at_k", sa.Float(), nullable=True),
        sa.Column("reciprocal_rank", sa.Float(), nullable=True),
        sa.Column("recall_at_k", sa.Float(), nullable=True),
        sa.Column("ndcg_at_k", sa.Float(), nullable=True),
        sa.Column("delivered_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("trap_at_1", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("trap_in_top_k", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("degraded", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "detail_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("run_id", "stage", "case_id"),
    )
    op.create_index(
        "ix_eval_run_cases_run_stage_order",
        "eval_run_cases",
        ["run_id", "stage", "case_order"],
    )
    op.create_index(
        "ix_eval_run_cases_run_case",
        "eval_run_cases",
        ["run_id", "case_id"],
    )
    op.create_index(
        "ix_eval_run_cases_run_stage_type",
        "eval_run_cases",
        ["run_id", "stage", "type"],
    )
    op.create_index(
        "ix_eval_run_cases_run_stage_rr",
        "eval_run_cases",
        ["run_id", "stage", "reciprocal_rank"],
    )

    op.create_table(
        "ragas_eval_runs",
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="queued"),
        sa.Column("judge_model", sa.String(length=128), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=True),
        sa.Column("dataset_id", sa.String(length=64), nullable=True),
        sa.Column("dataset_version", sa.String(length=32), nullable=True),
        sa.Column("dataset_fingerprint", sa.String(length=32), nullable=True),
        sa.Column("query_variant", sa.String(length=128), nullable=True),
        sa.Column(
            "endpoints",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("progress", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "endpoints_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("report_markdown", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("run_id"),
    )
    op.create_index("ix_ragas_eval_runs_status", "ragas_eval_runs", ["status"])
    op.create_index("ix_ragas_eval_runs_dataset_id", "ragas_eval_runs", ["dataset_id"])
    op.create_index("ix_ragas_eval_runs_created", "ragas_eval_runs", ["created_at"])
    op.create_index(
        "ix_ragas_eval_runs_status_created",
        "ragas_eval_runs",
        ["status", "created_at"],
    )

    op.create_table(
        "ragas_eval_cases",
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("endpoint", sa.String(length=32), nullable=False),
        sa.Column("case_id", sa.String(length=128), nullable=False),
        sa.Column("case_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("type", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("question", sa.Text(), nullable=False, server_default=""),
        sa.Column("cp", sa.Float(), nullable=True),
        sa.Column("cr", sa.Float(), nullable=True),
        sa.Column("faithfulness", sa.Float(), nullable=True),
        sa.Column("answer_relevancy", sa.Float(), nullable=True),
        sa.Column("min_score", sa.Float(), nullable=True),
        sa.Column("avg_score", sa.Float(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "detail_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("run_id", "endpoint", "case_id"),
    )
    op.create_index(
        "ix_ragas_eval_cases_run_ep_order",
        "ragas_eval_cases",
        ["run_id", "endpoint", "case_order"],
    )
    op.create_index(
        "ix_ragas_eval_cases_run_case",
        "ragas_eval_cases",
        ["run_id", "case_id"],
    )
    op.create_index(
        "ix_ragas_eval_cases_run_ep_type",
        "ragas_eval_cases",
        ["run_id", "endpoint", "type"],
    )


def downgrade() -> None:
    op.drop_index("ix_ragas_eval_cases_run_ep_type", table_name="ragas_eval_cases")
    op.drop_index("ix_ragas_eval_cases_run_case", table_name="ragas_eval_cases")
    op.drop_index("ix_ragas_eval_cases_run_ep_order", table_name="ragas_eval_cases")
    op.drop_table("ragas_eval_cases")

    op.drop_index("ix_ragas_eval_runs_status_created", table_name="ragas_eval_runs")
    op.drop_index("ix_ragas_eval_runs_created", table_name="ragas_eval_runs")
    op.drop_index("ix_ragas_eval_runs_dataset_id", table_name="ragas_eval_runs")
    op.drop_index("ix_ragas_eval_runs_status", table_name="ragas_eval_runs")
    op.drop_table("ragas_eval_runs")

    op.drop_index("ix_eval_run_cases_run_stage_rr", table_name="eval_run_cases")
    op.drop_index("ix_eval_run_cases_run_stage_type", table_name="eval_run_cases")
    op.drop_index("ix_eval_run_cases_run_case", table_name="eval_run_cases")
    op.drop_index("ix_eval_run_cases_run_stage_order", table_name="eval_run_cases")
    op.drop_table("eval_run_cases")
