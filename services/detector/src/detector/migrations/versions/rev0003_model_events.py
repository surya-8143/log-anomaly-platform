"""Add detector.model_events: each load at start, swap, refused version and fallback to
the cache, so it is known which model version judged when (ADR 0046).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "model_events",
        sa.Column("event_id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("model", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("previous", sa.Integer(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('loaded', 'cached', 'swapped', 'refused')",
            name=op.f("ck_model_events_kind"),
        ),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_model_events")),
        schema="detector",
    )
    op.create_index(
        op.f("ix_model_events_at"), "model_events", ["at"], unique=False, schema="detector"
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_model_events_at"), table_name="model_events", schema="detector")
    op.drop_table("model_events", schema="detector")
