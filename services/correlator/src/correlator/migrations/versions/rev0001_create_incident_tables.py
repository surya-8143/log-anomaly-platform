"""Create incidents.incidents, incidents.incident_anomalies and incidents.incident_events:
every incident, the anomalies that opened or joined it, and what happened to it.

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
        "incidents",
        sa.Column("incident_id", sa.String(32), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("services", postgresql.ARRAY(sa.String(64)), nullable=False),
        sa.Column("silent_services", postgresql.ARRAY(sa.String(64)), nullable=False),
        sa.Column("error_services", postgresql.ARRAY(sa.String(64)), nullable=False),
        sa.Column("windows", sa.Integer(), nullable=False),
        sa.Column("traces", sa.Integer(), nullable=False),
        sa.Column("unseen", postgresql.JSONB(), nullable=False),
        sa.Column("sample_traces", postgresql.ARRAY(sa.String(32)), nullable=False),
        sa.CheckConstraint("status IN ('open', 'resolved')", name=op.f("ck_incidents_status")),
        sa.CheckConstraint(
            "severity IN ('minor', 'major', 'critical')", name=op.f("ck_incidents_severity")
        ),
        sa.CheckConstraint(
            "(status = 'open') = (resolved_at IS NULL)", name=op.f("ck_incidents_resolved")
        ),
        sa.PrimaryKeyConstraint("incident_id", name=op.f("pk_incidents")),
        schema="incidents",
    )
    op.create_index(
        op.f("ix_incidents_started_at"), "incidents", ["started_at"], schema="incidents"
    )
    op.create_index(
        "ix_incidents_one_open",
        "incidents",
        ["status"],
        unique=True,
        schema="incidents",
        postgresql_where=sa.text("status = 'open'"),
    )
    op.create_table(
        "incident_anomalies",
        sa.Column("anomaly_id", sa.String(32), nullable=False),
        sa.Column("incident_id", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("services", postgresql.ARRAY(sa.String(64)), nullable=False),
        sa.Column("trace_id", sa.String(32), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("threshold", sa.Float(), nullable=True),
        sa.Column("lines", sa.Integer(), nullable=False),
        sa.Column("errors", sa.Integer(), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('window', 'trace')", name=op.f("ck_incident_anomalies_kind")),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.incidents.incident_id"],
            name=op.f("fk_incident_anomalies_incident_id_incidents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("anomaly_id", name=op.f("pk_incident_anomalies")),
        schema="incidents",
    )
    op.create_index(
        op.f("ix_incident_anomalies_incident_id"),
        "incident_anomalies",
        ["incident_id"],
        schema="incidents",
    )
    op.create_table(
        "incident_events",
        sa.Column("event_id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("incident_id", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('opened', 'escalated', 'resolved')", name=op.f("ck_incident_events_kind")
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.incidents.incident_id"],
            name=op.f("fk_incident_events_incident_id_incidents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_incident_events")),
        schema="incidents",
    )
    op.create_index(
        op.f("ix_incident_events_incident_id"),
        "incident_events",
        ["incident_id"],
        schema="incidents",
    )


def downgrade() -> None:
    op.drop_table("incident_events", schema="incidents")
    op.drop_table("incident_anomalies", schema="incidents")
    op.drop_table("incidents", schema="incidents")
