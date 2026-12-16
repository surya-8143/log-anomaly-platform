"""Create chaos.campaigns, and link each fault to the campaign that started it.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "campaigns",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("scenarios", postgresql.JSONB(), nullable=False),
        sa.Column("gap_min_s", sa.Float(), nullable=False),
        sa.Column("gap_max_s", sa.Float(), nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column("plan", postgresql.JSONB(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("planned_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'ended', 'stopped', 'failed', 'aborted')",
            name=op.f("ck_campaigns_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_campaigns")),
        schema="chaos",
    )
    op.add_column(
        "faults", sa.Column("campaign_id", sa.BigInteger(), nullable=True), schema="chaos"
    )
    op.create_foreign_key(
        op.f("fk_faults_campaign_id_campaigns"),
        "faults",
        "campaigns",
        ["campaign_id"],
        ["id"],
        source_schema="chaos",
        referent_schema="chaos",
    )
    op.create_index(op.f("ix_faults_campaign_id"), "faults", ["campaign_id"], schema="chaos")


def downgrade() -> None:
    op.drop_index(op.f("ix_faults_campaign_id"), table_name="faults", schema="chaos")
    op.drop_constraint(
        op.f("fk_faults_campaign_id_campaigns"), "faults", type_="foreignkey", schema="chaos"
    )
    op.drop_column("faults", "campaign_id", schema="chaos")
    op.drop_table("campaigns", schema="chaos")
