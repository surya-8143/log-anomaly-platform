"""Create detector.window_scores and detector.anomalies: every scored window, and every
anomaly sent on the anomalies topic.

Revision ID: 0001
Revises:
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "window_scores",
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("service", sa.String(64), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("alert", sa.Boolean(), nullable=False),
        sa.Column("lines", sa.Integer(), nullable=False),
        sa.Column("errors", sa.Integer(), nullable=False),
        sa.Column("model_version", sa.Integer(), nullable=True),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("start_at", "service", name=op.f("pk_window_scores")),
        schema="detector",
    )
    op.create_table(
        "anomalies",
        sa.Column("anomaly_id", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("services", postgresql.ARRAY(sa.String(64)), nullable=False),
        sa.Column("trace_id", sa.String(32), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("threshold", sa.Float(), nullable=True),
        sa.Column("lines", sa.Integer(), nullable=False),
        sa.Column("errors", sa.Integer(), nullable=False),
        sa.Column("keys", postgresql.JSONB(), nullable=True),
        sa.Column("unseen", postgresql.JSONB(), nullable=False),
        sa.Column("model", sa.String(32), nullable=False),
        sa.Column("model_version", sa.Integer(), nullable=True),
        sa.CheckConstraint("kind IN ('window', 'trace')", name=op.f("ck_anomalies_kind")),
        sa.PrimaryKeyConstraint("anomaly_id", name=op.f("pk_anomalies")),
        schema="detector",
    )
    op.create_index(
        op.f("ix_anomalies_start_at"), "anomalies", ["start_at"], unique=False, schema="detector"
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_anomalies_start_at"), table_name="anomalies", schema="detector")
    op.drop_table("anomalies", schema="detector")
    op.drop_table("window_scores", schema="detector")
