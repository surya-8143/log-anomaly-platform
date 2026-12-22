"""Add incidents.incident_events.published_at: when events.live confirmed an event, null
until then, so the events table is also the live topic's outbox (ADR 0055).

Events stored before this revision are history, not live news: they are marked as
handled now, never sent.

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
    op.add_column(
        "incident_events",
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        schema="incidents",
    )
    op.execute("UPDATE incidents.incident_events SET published_at = now()")
    op.create_index(
        "ix_incident_events_unpublished",
        "incident_events",
        ["event_id"],
        unique=False,
        schema="incidents",
        postgresql_where=sa.text("published_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_incident_events_unpublished", table_name="incident_events", schema="incidents"
    )
    op.drop_column("incident_events", "published_at", schema="incidents")
