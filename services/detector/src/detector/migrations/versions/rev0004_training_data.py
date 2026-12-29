"""Add detector.training_windows and detector.training_traces: what the next models learn
from, kept longer than the log lines (ADR 0104).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "training_windows",
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("service", sa.String(64), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("keys", postgresql.JSONB(), nullable=False),
        sa.Column("lines", sa.Integer(), nullable=False),
        sa.Column("errors", sa.Integer(), nullable=False),
        sa.Column("warnings", sa.Integer(), nullable=False),
        sa.Column("requests", sa.Integer(), nullable=False),
        sa.Column("server_errors", sa.Integer(), nullable=False),
        sa.Column("duration_p50_ms", sa.Float(), nullable=True),
        sa.Column("duration_p95_ms", sa.Float(), nullable=True),
        sa.Column("duration_max_ms", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("start_at", "service", name=op.f("pk_training_windows")),
        schema="detector",
    )
    op.create_table(
        "training_traces",
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pattern_id", sa.String(32), nullable=False),
        sa.Column("keys", postgresql.JSONB(), nullable=False),
        sa.Column("traces", sa.Integer(), nullable=False),
        sa.Column("errors", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("start_at", "pattern_id", name=op.f("pk_training_traces")),
        schema="detector",
    )


def downgrade() -> None:
    op.drop_table("training_traces", schema="detector")
    op.drop_table("training_windows", schema="detector")
