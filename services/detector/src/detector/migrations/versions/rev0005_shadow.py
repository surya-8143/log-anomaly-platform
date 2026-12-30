"""Add detector.shadow_minutes: what a challenger said of each minute, beside the champion;
and the kinds of model events that tell of it (ADR 0106).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = "kind IN ('loaded', 'cached', 'swapped', 'refused')"
AFTER = (
    "kind IN ('loaded', 'cached', 'swapped', 'refused', 'passed', 'rejected', 'shadow',"
    " 'promoted', 'dropped')"
)


def upgrade() -> None:
    op.create_table(
        "shadow_minutes",
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("model", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("champion_version", sa.Integer(), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("judged", sa.Integer(), nullable=False),
        sa.Column("alerts", sa.Integer(), nullable=False),
        sa.Column("champion_alerts", sa.Integer(), nullable=False),
        sa.Column("verdict_ms", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("start_at", "model", "version", name=op.f("pk_shadow_minutes")),
        schema="detector",
    )
    op.drop_constraint(op.f("ck_model_events_kind"), "model_events", schema="detector")
    op.create_check_constraint(
        op.f("ck_model_events_kind"), "model_events", AFTER, schema="detector"
    )


def downgrade() -> None:
    op.execute(f"DELETE FROM detector.model_events WHERE NOT ({BEFORE})")  # noqa: S608 (fixed text)
    op.drop_constraint(op.f("ck_model_events_kind"), "model_events", schema="detector")
    op.create_check_constraint(
        op.f("ck_model_events_kind"), "model_events", BEFORE, schema="detector"
    )
    op.drop_table("shadow_minutes", schema="detector")
