"""Add detector.retrainings: every run of the retraining, who asked for it, and what came of
it (ADR 0108). `logad` writes it, as it does model_events (ADR 0106).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "retrainings",
        sa.Column("run_id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("asked_by", sa.String(8), nullable=False),
        sa.Column("request_id", sa.BigInteger(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("results", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint(
            "asked_by IN ('schedule', 'admin', 'hand')", name=op.f("ck_retrainings_asked_by")
        ),
        sa.CheckConstraint(
            "status IN ('running', 'trained', 'nothing', 'failed')",
            name=op.f("ck_retrainings_status"),
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_retrainings")),
        schema="detector",
    )


def downgrade() -> None:
    op.drop_table("retrainings", schema="detector")
