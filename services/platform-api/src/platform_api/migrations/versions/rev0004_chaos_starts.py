"""Create api.chaos_starts: every fault started through the API, and by whom (ADR 0054).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chaos_starts",
        sa.Column("start_id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.String(length=8), nullable=False),
        sa.Column("scenario", sa.String(length=32), nullable=False),
        sa.Column("duration_s", sa.Integer(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fault_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("role IN ('admin', 'viewer')", name=op.f("ck_chaos_starts_role")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["api.users.user_id"],
            name=op.f("fk_chaos_starts_user_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("start_id", name=op.f("pk_chaos_starts")),
        schema="api",
    )
    op.create_index(op.f("ix_chaos_starts_role"), "chaos_starts", ["role", "at"], schema="api")


def downgrade() -> None:
    op.drop_table("chaos_starts", schema="api")
