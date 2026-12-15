"""Create log_events (one partition per day), log_templates and parser_state.

Revision ID: 0001
Revises:
Create Date: 2026-12-16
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
    # Only the parent table: the ingestor adds one partition per day as days appear,
    # and the retention job (task 4.5) drops old days whole.
    op.create_table(
        "log_events",
        sa.Column("time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("event_id", sa.String(32), nullable=False),
        sa.Column("service", sa.String(64), nullable=False),
        sa.Column("severity", sa.String(16), nullable=True),
        sa.Column("template_id", sa.Integer(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("attributes", postgresql.JSONB(), nullable=False),
        sa.Column("trace_id", sa.String(32), nullable=True),
        sa.Column("span_id", sa.String(16), nullable=True),
        sa.Column("stream", sa.String(8), nullable=True),
        sa.Column(
            "ingested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("time", "event_id", name=op.f("pk_log_events")),
        postgresql_partition_by="RANGE (time)",
    )
    # Indexes on the parent apply to every partition, also those made later.
    op.create_index(op.f("ix_log_events_service"), "log_events", ["service", "time"])
    op.create_index(op.f("ix_log_events_template_id"), "log_events", ["template_id", "time"])
    op.create_index(
        op.f("ix_log_events_trace_id"),
        "log_events",
        ["trace_id"],
        postgresql_where=sa.text("trace_id IS NOT NULL"),
    )
    op.create_table(
        "log_templates",
        sa.Column("template_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("template", sa.Text(), nullable=False),
        sa.Column(
            "first_seen", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("template_id", name=op.f("pk_log_templates")),
    )
    op.create_table(
        "parser_state",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("state", sa.LargeBinary(), nullable=False),
        sa.Column(
            "saved_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_parser_state_one_row")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_parser_state")),
    )


def downgrade() -> None:
    op.drop_table("parser_state")
    op.drop_table("log_templates")
    op.drop_table("log_events")  # with its partitions and indexes
