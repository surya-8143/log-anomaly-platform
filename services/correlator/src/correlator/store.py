"""The correlator's tables in platform-db, in their own schema, `incidents` (ADR 0041).

- **incidents:** every incident, as it is now: written again whenever it changes. At
  most one is open (a partial unique index says so).
- **incident_anomalies:** every anomaly the correlator took, and the incident it opened
  or joined. An anomaly ID found here is a repeat (the topic delivers at least once).
- **incident_events:** what happened to each incident (opened, escalated, resolved), in
  order. It is also two **outboxes**: the notifier's (ADR 0042), where an event is
  stored with no `notified_at` and marked once Discord has taken it (or once it is too
  old to send); and the live topic's (ADR 0055), where it has no `published_at` until
  events.live has confirmed it.

A batch's changes are written in one transaction, before the batch is marked as read:
after a crash, the open incident is loaded back from here and the batch is read again,
its anomalies skipped as repeats. Like the other services, it migrates only its own
schema, with its own Alembic version table there.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, insert
from sqlalchemy.exc import SQLAlchemyError

from correlator.correlate import Changes, Event, EventKind, Incident, Link, Severity
from correlator.discord import Notice, Outcome

SCHEMA = "incidents"

metadata = MetaData(
    schema=SCHEMA,
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    },
)

incidents = Table(
    "incidents",
    metadata,
    Column("incident_id", String(32), primary_key=True),  # its first anomaly's ID
    Column("status", String(8), nullable=False),
    Column("severity", String(8), nullable=False),
    # The lines' own time: its anomalies' earliest start and latest end.
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("last_end_at", DateTime(timezone=True), nullable=False),
    # Wall clocks: the detector's, for its first anomaly; the correlator's, for the rest.
    Column("detected_at", DateTime(timezone=True), nullable=False),
    Column("opened_at", DateTime(timezone=True), nullable=False),
    Column("resolved_at", DateTime(timezone=True)),
    Column("services", ARRAY(String(64)), nullable=False),  # in the order they first alerted
    Column("silent_services", ARRAY(String(64)), nullable=False),
    Column("error_services", ARRAY(String(64)), nullable=False),
    Column("windows", Integer, nullable=False),  # anomalous service-minutes
    Column("traces", Integer, nullable=False),  # anomalous requests
    Column("unseen", JSONB, nullable=False),  # [{"key": ..., "lines": ...}], most lines first
    Column("sample_traces", ARRAY(String(32)), nullable=False),
    CheckConstraint("status IN ('open', 'resolved')", name="status"),
    CheckConstraint("severity IN ('minor', 'major', 'critical')", name="severity"),
    CheckConstraint("(status = 'open') = (resolved_at IS NULL)", name="resolved"),
    Index(None, "started_at"),
    # One open incident at most (ADR 0041).
    Index(
        "ix_incidents_one_open",
        "status",
        unique=True,
        postgresql_where=text("status = 'open'"),
    ),
)

incident_anomalies = Table(
    "incident_anomalies",
    metadata,
    Column("anomaly_id", String(32), primary_key=True),
    Column(
        "incident_id",
        String(32),
        ForeignKey(incidents.c.incident_id, ondelete="CASCADE"),
        nullable=False,
    ),
    # The anomaly's own fields (contracts/anomalies.schema.json), for the timeline.
    Column("kind", String(8), nullable=False),
    Column("start_at", DateTime(timezone=True), nullable=False),
    Column("end_at", DateTime(timezone=True), nullable=False),
    Column("services", ARRAY(String(64)), nullable=False),
    Column("trace_id", String(32)),
    Column("score", Float),
    Column("threshold", Float),
    Column("lines", Integer, nullable=False),
    Column("errors", Integer, nullable=False),
    Column("detected_at", DateTime(timezone=True), nullable=False),
    Column("joined_at", DateTime(timezone=True), nullable=False),  # the correlator's clock
    CheckConstraint("kind IN ('window', 'trace')", name="kind"),
    Index(None, "incident_id"),
)

incident_events = Table(
    "incident_events",
    metadata,
    Column("event_id", BigInteger, Identity(always=True), primary_key=True),  # their order
    Column(
        "incident_id",
        String(32),
        ForeignKey(incidents.c.incident_id, ondelete="CASCADE"),
        nullable=False,
    ),
    Column("kind", String(16), nullable=False),
    Column("severity", String(8), nullable=False),  # the incident's, when it happened
    Column("at", DateTime(timezone=True), nullable=False),  # the correlator's clock
    # When the notifier handled it; null: not yet (the outbox, ADR 0042).
    Column("notified_at", DateTime(timezone=True)),
    # How: sent, expired (too old to send) or rejected (Discord refused the message).
    Column("notification", String(16)),
    # When events.live confirmed it; null: not yet (the live outbox, ADR 0055).
    Column("published_at", DateTime(timezone=True)),
    CheckConstraint("kind IN ('opened', 'escalated', 'resolved')", name="kind"),
    CheckConstraint("notification IN ('sent', 'expired', 'rejected')", name="notification"),
    CheckConstraint("(notified_at IS NULL) = (notification IS NULL)", name="notified"),
    Index(None, "incident_id"),
    # Only the few events not handled yet: finding them stays cheap however many there are.
    Index(
        "ix_incident_events_unsent",
        "event_id",
        postgresql_where=text("notified_at IS NULL"),
    ),
    Index(
        "ix_incident_events_unpublished",
        "event_id",
        postgresql_where=text("published_at IS NULL"),
    ),
)

# The number of the Postgres advisory lock that only the running correlator holds.
CORRELATOR_LOCK = 0x434F52  # "COR"

CHUNK = 1_000  # rows per INSERT: Postgres takes at most 65,535 values in one statement


def incident_row(incident: Incident) -> dict[str, Any]:
    return {
        "incident_id": incident.incident_id,
        "status": incident.status,
        "severity": incident.severity,
        "started_at": incident.started,
        "last_end_at": incident.last_end,
        "detected_at": incident.detected_at,
        "opened_at": incident.opened_at,
        "resolved_at": incident.resolved_at,
        "services": incident.services,
        "silent_services": incident.silent_services,
        "error_services": incident.error_services,
        "windows": incident.windows,
        "traces": incident.traces,
        "unseen": [{"key": key, "lines": lines} for key, lines in incident.top_unseen()],
        "sample_traces": incident.sample_traces,
    }


def incident_from_row(row: Mapping[str, Any]) -> Incident:
    """The incident a stored row was made from (the reverse of `incident_row`)."""
    resolved_at = row["resolved_at"]
    return Incident(
        incident_id=row["incident_id"],
        severity=cast(Severity, row["severity"]),
        started=row["started_at"].astimezone(UTC),
        last_end=row["last_end_at"].astimezone(UTC),
        detected_at=row["detected_at"].astimezone(UTC),
        opened_at=row["opened_at"].astimezone(UTC),
        resolved_at=None if resolved_at is None else resolved_at.astimezone(UTC),
        services=list(row["services"]),
        silent_services=list(row["silent_services"]),
        error_services=list(row["error_services"]),
        windows=row["windows"],
        traces=row["traces"],
        unseen=Counter({item["key"]: item["lines"] for item in row["unseen"]}),
        sample_traces=list(row["sample_traces"]),
    )


def link_row(link: Link) -> dict[str, Any]:
    anomaly = link.anomaly
    return {
        "anomaly_id": anomaly.anomaly_id,
        "incident_id": link.incident_id,
        "kind": anomaly.kind,
        "start_at": anomaly.start,
        "end_at": anomaly.end,
        "services": anomaly.services,
        "trace_id": anomaly.trace_id,
        "score": anomaly.score,
        "threshold": anomaly.threshold,
        "lines": anomaly.lines,
        "errors": anomaly.errors,
        "detected_at": anomaly.detected_at,
        "joined_at": link.joined_at,
    }


def event_row(event: Event) -> dict[str, Any]:
    return {
        "incident_id": event.incident_id,
        "kind": event.kind,
        "severity": event.severity,
        "at": event.at,
    }


def _chunks(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    return [rows[i : i + CHUNK] for i in range(0, len(rows), CHUNK)]


class Store:
    """The correlator's reads and writes in platform-db."""

    def __init__(self, database_url: str) -> None:
        self.engine = create_engine(database_url, pool_pre_ping=True)

    @contextmanager
    def lock(self, on_wait: Callable[[], None] = lambda: None) -> Iterator[None]:
        """Holds the correlator's lock for as long as the block runs: a second correlator
        would open incidents of its own. If another one holds it, calls `on_wait`, then
        waits for that one to stop."""
        with self.engine.connect() as connection:
            if not connection.scalar(select(func.pg_try_advisory_lock(CORRELATOR_LOCK))):
                on_wait()
                connection.scalar(select(func.pg_advisory_lock(CORRELATOR_LOCK)))
            connection.commit()
            try:
                yield
            finally:
                # If the database went away, so did the lock (it belongs to the session).
                with suppress(SQLAlchemyError):
                    connection.scalar(select(func.pg_advisory_unlock(CORRELATOR_LOCK)))
                    connection.commit()

    def open_incident(self) -> Incident | None:
        """The open incident a previous run left, if any."""
        query = select(incidents).where(incidents.c.status == "open")
        with self.engine.connect() as connection:
            row = connection.execute(query).mappings().one_or_none()
        return None if row is None else incident_from_row(dict(row))

    def known(self, anomaly_ids: Collection[str]) -> set[str]:
        """Those of the anomaly IDs already taken: repeats."""
        found: set[str] = set()
        ids = list(anomaly_ids)
        if not ids:
            return found
        with self.engine.connect() as connection:
            for start in range(0, len(ids), CHUNK):
                query = select(incident_anomalies.c.anomaly_id).where(
                    incident_anomalies.c.anomaly_id.in_(ids[start : start + CHUNK])
                )
                found.update(connection.scalars(query))
        return found

    def save(self, changes: Changes) -> None:
        """Writes a batch's changes in one transaction: incidents (as they are now),
        then their new anomalies and events."""
        # One statement each (a batch changes one or two), the resolved ones first: an
        # incident resolved in this batch leaves the one open place to the next.
        ordered = sorted(changes.incidents.values(), key=lambda incident: incident.is_open)
        with self.engine.begin() as connection:
            for incident in ordered:
                statement = insert(incidents).values(incident_row(incident))
                columns = {
                    column.name: statement.excluded[column.name]
                    for column in incidents.columns
                    if not column.primary_key
                }
                connection.execute(
                    statement.on_conflict_do_update(index_elements=["incident_id"], set_=columns)
                )
            for chunk in _chunks([link_row(link) for link in changes.links]):
                connection.execute(insert(incident_anomalies).values(chunk))
            for chunk in _chunks([event_row(event) for event in changes.events]):
                connection.execute(insert(incident_events).values(chunk))

    def unsent(self, limit: int) -> list[Notice]:
        """Events not handled by the notifier yet, oldest first, at most `limit`, each with
        its incident as it is now."""
        return self._waiting(incident_events.c.notified_at, limit)

    def unpublished(self, limit: int) -> list[Notice]:
        """Events not confirmed by events.live yet, oldest first, at most `limit`, each
        with its incident as it is now."""
        return self._waiting(incident_events.c.published_at, limit)

    def mark_published(self, event_ids: Sequence[int], at: datetime) -> None:
        """Takes the events out of the live outbox."""
        with self.engine.begin() as connection:
            connection.execute(
                update(incident_events)
                .where(incident_events.c.event_id.in_(event_ids))
                .where(incident_events.c.published_at.is_(None))
                .values(published_at=at)
            )

    def _waiting(self, handled: Column[datetime], limit: int) -> list[Notice]:
        """Events whose `handled` column is null: one outbox's."""
        query = (
            select(
                incident_events.c.event_id,
                incident_events.c.kind.label("event_kind"),
                incident_events.c.severity.label("event_severity"),
                incident_events.c.at.label("event_at"),
                incidents,
            )
            .join_from(incident_events, incidents)
            .where(handled.is_(None))
            .order_by(incident_events.c.event_id)
            .limit(limit)
        )
        with self.engine.connect() as connection:
            rows = [dict(row) for row in connection.execute(query).mappings()]
        return [
            Notice(
                event_id=row["event_id"],
                event=Event(
                    incident_id=row["incident_id"],
                    kind=cast(EventKind, row["event_kind"]),
                    severity=cast(Severity, row["event_severity"]),
                    at=row["event_at"].astimezone(UTC),
                ),
                incident=incident_from_row(row),
            )
            for row in rows
        ]

    def mark_notified(self, event_ids: Sequence[int], outcome: Outcome, at: datetime) -> None:
        """Takes the events out of the outbox."""
        with self.engine.begin() as connection:
            connection.execute(
                update(incident_events)
                .where(incident_events.c.event_id.in_(event_ids))
                .where(incident_events.c.notified_at.is_(None))
                .values(notified_at=at, notification=outcome)
            )

    def close(self) -> None:
        self.engine.dispose()
