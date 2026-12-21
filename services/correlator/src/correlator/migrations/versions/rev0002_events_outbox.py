"""Add incidents.incident_events.notified_at and .notification: when and how the Discord
notifier handled an event, null until then, so the events table is also its outbox
(ADR 0042).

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
        "incident_events",
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
        schema="incidents",
    )
    op.add_column(
        "incident_events",
        sa.Column("notification", sa.String(16), nullable=True),
        schema="incidents",
    )
    op.create_check_constraint(
        op.f("ck_incident_events_notification"),
        "incident_events",
        "notification IN ('sent', 'expired', 'rejected')",
        schema="incidents",
    )
    op.create_check_constraint(
        op.f("ck_incident_events_notified"),
        "incident_events",
        "(notified_at IS NULL) = (notification IS NULL)",
        schema="incidents",
    )
    op.create_index(
        "ix_incident_events_unsent",
        "incident_events",
        ["event_id"],
        unique=False,
        schema="incidents",
        postgresql_where=sa.text("notified_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_incident_events_unsent", table_name="incident_events", schema="incidents")
    op.drop_constraint(
        op.f("ck_incident_events_notified"), "incident_events", type_="check", schema="incidents"
    )
    op.drop_constraint(
        op.f("ck_incident_events_notification"),
        "incident_events",
        type_="check",
        schema="incidents",
    )
    op.drop_column("incident_events", "notification", schema="incidents")
    op.drop_column("incident_events", "notified_at", schema="incidents")
