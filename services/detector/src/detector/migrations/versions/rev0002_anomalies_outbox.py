"""Add detector.anomalies.published_at: when the anomalies topic confirmed an anomaly,
null until then, so the anomalies table is also the detector's outbox (ADR 0037).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "anomalies",
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        schema="detector",
    )
    op.create_index(
        "ix_anomalies_unpublished",
        "anomalies",
        ["detected_at", "anomaly_id"],
        unique=False,
        schema="detector",
        postgresql_where=sa.text("published_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_anomalies_unpublished", table_name="anomalies", schema="detector")
    op.drop_column("anomalies", "published_at", schema="detector")
