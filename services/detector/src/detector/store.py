"""The detector's tables in platform-db, in their own schema, `detector` (ADR 0036).

- **window_scores:** every window the detector scored, one row per service and minute,
  alerting or not: the dashboard draws scores over time from it, and the evaluation
  (task 5.6) can try other thresholds without running the detector again.
- **anomalies:** every anomaly, as sent on the `anomalies` topic (its contract,
  ``contracts/anomalies.schema.json``), one row per anomaly ID.
- **model_events:** what happened to the models (model_events.py, ADR 0046): each load
  at start, swap, refused version and fallback to the cache, in the order it happened.
- **training_windows, training_traces:** what the next models learn from (training.py, ADR
  0104): each service's minute and each pattern of its traces, for ``TRAINING_DAYS``.
- **shadow_minutes:** what a challenger said of each minute, beside the champion (shadow.py,
  ADR 0106), for ``TRAINING_DAYS`` too.
- **retrainings:** every run of the retraining, and what came of it. `logad` writes it (ADR
  0108), as it does the model events of new versions.

Rows are written once: a verdict made again after a restart (the same window, or the
same anomaly ID) is skipped. Each service migrates only its own schema (its Alembic
version table is there too), so these tables never touch log-ingestor's or
chaos-controller's.

The anomalies table is also the detector's **outbox** (ADR 0037): an anomaly is stored
first, with no `published_at`, and marked once the topic has confirmed it. Anomalies a
crash left unmarked are sent at the next start, so none is lost between the two.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, insert
from sqlalchemy.exc import SQLAlchemyError

from detector.detect import WindowScore
from detector.drift import Scored, Written
from detector.model_events import KINDS, ModelEvent
from detector.shadow import ShadowMinute
from detector.training import TrainingMinute, TrainingTraces, TrainingWindow
from py_common.contracts import Anomaly

SCHEMA = "detector"

metadata = MetaData(
    schema=SCHEMA,
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "pk": "pk_%(table_name)s",
    },
)

window_scores = Table(
    "window_scores",
    metadata,
    # The minute [start_at, end_at) of one service (`end` is a reserved word in SQL).
    Column("start_at", DateTime(timezone=True), primary_key=True),
    Column("service", String(64), primary_key=True),
    Column("end_at", DateTime(timezone=True), nullable=False),
    Column("score", Float, nullable=False),
    Column("threshold", Float, nullable=False),
    Column("alert", Boolean, nullable=False),  # score >= threshold
    Column("lines", Integer, nullable=False),
    Column("errors", Integer, nullable=False),
    Column("model_version", Integer),  # null: loaded from a folder
    Column("scored_at", DateTime(timezone=True), nullable=False),  # the detector's clock
)

anomalies = Table(
    "anomalies",
    metadata,
    Column("anomaly_id", String(32), primary_key=True),
    Column("kind", String(8), nullable=False),
    Column("detected_at", DateTime(timezone=True), nullable=False),
    Column("start_at", DateTime(timezone=True), nullable=False),
    Column("end_at", DateTime(timezone=True), nullable=False),
    Column("services", ARRAY(String(64)), nullable=False),
    Column("trace_id", String(32)),
    Column("score", Float),
    Column("threshold", Float),
    Column("lines", Integer, nullable=False),
    Column("errors", Integer, nullable=False),
    Column("keys", JSONB),  # a trace's keys in time order; null for a window
    Column("unseen", JSONB, nullable=False),  # [{"key": ..., "lines": ...}]
    Column("model", String(32), nullable=False),
    Column("model_version", Integer),
    # When the anomalies topic confirmed it; null: not sent yet (the outbox, ADR 0037).
    Column("published_at", DateTime(timezone=True)),
    CheckConstraint("kind IN ('window', 'trace')", name="kind"),
    Index(None, "start_at"),
    # Only the few rows not sent yet: finding them stays cheap however many are stored.
    Index(
        "ix_anomalies_unpublished",
        "detected_at",
        "anomaly_id",
        postgresql_where=text("published_at IS NULL"),
    ),
)

model_events = Table(
    "model_events",
    metadata,
    Column("event_id", BigInteger, Identity(always=True), primary_key=True),  # their order
    Column("at", DateTime(timezone=True), nullable=False),  # the detector's clock
    Column("model", String(32), nullable=False),
    Column("kind", String(8), nullable=False),
    Column("version", Integer),  # null: loaded from a folder
    Column("sha256", String(64)),  # the version's manifest
    Column("previous", Integer),  # swapped: the version it replaced
    Column("detail", Text),  # cached, refused: why
    CheckConstraint(f"kind IN {KINDS}", name="kind"),
    Index(None, "at"),
)

training_windows = Table(
    "training_windows",
    metadata,
    # One service's minute, as in window_scores, but of every service that wrote a line.
    Column("start_at", DateTime(timezone=True), primary_key=True),
    Column("service", String(64), primary_key=True),
    Column("end_at", DateTime(timezone=True), nullable=False),
    Column("keys", JSONB, nullable=False),  # {key: how many lines}
    Column("lines", Integer, nullable=False),
    Column("errors", Integer, nullable=False),
    Column("warnings", Integer, nullable=False),
    Column("requests", Integer, nullable=False),
    Column("server_errors", Integer, nullable=False),
    Column("duration_p50_ms", Float),  # null: no request with a duration
    Column("duration_p95_ms", Float),
    Column("duration_max_ms", Float),
)

training_traces = Table(
    "training_traces",
    metadata,
    # The minute their last line was written in.
    Column("start_at", DateTime(timezone=True), primary_key=True),
    Column("pattern_id", String(32), primary_key=True),  # a hash: `keys` may be long
    Column("keys", JSONB, nullable=False),  # the pattern: a trace's keys, sorted
    Column("traces", Integer, nullable=False),  # how many had it
    Column("errors", Integer, nullable=False),  # error lines in each
)

shadow_minutes = Table(
    "shadow_minutes",
    metadata,
    Column("start_at", DateTime(timezone=True), primary_key=True),
    Column("model", String(32), primary_key=True),
    Column("version", Integer, primary_key=True, autoincrement=False),  # the challenger's
    Column("champion_version", Integer, nullable=False),  # the one that ran
    Column("end_at", DateTime(timezone=True), nullable=False),
    Column("judged", Integer, nullable=False),  # services (shop_windows) or requests
    Column("alerts", Integer, nullable=False),  # how many of them would have alerted
    Column("champion_alerts", Integer, nullable=False),
    Column("verdict_ms", Float, nullable=False),  # how long one of its verdicts took
)

retrainings = Table(
    "retrainings",
    metadata,
    Column("run_id", BigInteger, Identity(always=True), primary_key=True),
    Column("asked_by", String(8), nullable=False),
    # The newest of api.retraining_requests that it answers (another service's: no key).
    Column("request_id", BigInteger),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("ended_at", DateTime(timezone=True)),  # null: at work, or cut off
    Column("status", String(8), nullable=False),
    Column("detail", Text),
    Column("results", JSONB, nullable=False),  # each model's exam: version, passed, why, ...
    CheckConstraint("asked_by IN ('schedule', 'admin', 'hand')", name="asked_by"),
    CheckConstraint("status IN ('running', 'trained', 'nothing', 'failed')", name="status"),
)

# The number of the Postgres advisory lock that only the running detector holds.
DETECTOR_LOCK = 0x444554  # "DET"


def score_row(score: WindowScore, scored_at: datetime) -> dict[str, Any]:
    return {
        "start_at": score.start,
        "service": score.service,
        "end_at": score.end,
        "score": score.score,
        "threshold": score.threshold,
        "alert": score.alert,
        "lines": score.lines,
        "errors": score.errors,
        "model_version": score.model_version,
        "scored_at": scored_at,
    }


def anomaly_row(anomaly: Anomaly) -> dict[str, Any]:
    return {
        "anomaly_id": anomaly.anomaly_id,
        "kind": anomaly.kind,
        "detected_at": anomaly.detected_at,
        "start_at": anomaly.start,
        "end_at": anomaly.end,
        "services": anomaly.services,
        "trace_id": anomaly.trace_id,
        "score": anomaly.score,
        "threshold": anomaly.threshold,
        "lines": anomaly.lines,
        "errors": anomaly.errors,
        "keys": anomaly.keys,
        "unseen": [unseen.model_dump() for unseen in anomaly.unseen],
        "model": anomaly.model,
        "model_version": anomaly.model_version,
    }


def anomaly_from_row(row: Mapping[str, Any]) -> Anomaly:
    """The message a stored anomaly was made from (the reverse of `anomaly_row`)."""
    return Anomaly.model_validate(
        {
            "anomaly_id": row["anomaly_id"],
            "kind": row["kind"],
            "detected_at": row["detected_at"].astimezone(UTC),
            "start": row["start_at"].astimezone(UTC),
            "end": row["end_at"].astimezone(UTC),
            "services": row["services"],
            "trace_id": row["trace_id"],
            "score": row["score"],
            "threshold": row["threshold"],
            "lines": row["lines"],
            "errors": row["errors"],
            "keys": row["keys"],
            "unseen": row["unseen"],
            "model": row["model"],
            "model_version": row["model_version"],
        }
    )


def training_window_row(window: TrainingWindow) -> dict[str, Any]:
    row = asdict(window)
    return {"start_at": row.pop("start"), "end_at": row.pop("end"), **row}


def pattern_id(pattern: Sequence[str]) -> str:
    """32 hex characters, the same for the same keys."""
    return sha256("\n".join(pattern).encode()).hexdigest()[:32]


def training_traces_row(kept: TrainingTraces) -> dict[str, Any]:
    return {
        "start_at": kept.start,
        "pattern_id": pattern_id(kept.pattern),
        "keys": list(kept.pattern),
        "traces": kept.traces,
        "errors": kept.errors,
    }


CHUNK = 1_000  # rows per INSERT: Postgres takes at most 65,535 values in one statement


def _chunks(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    return [rows[i : i + CHUNK] for i in range(0, len(rows), CHUNK)]


class Store:
    """The detector's writes to platform-db."""

    def __init__(self, database_url: str) -> None:
        self.engine = create_engine(database_url, pool_pre_ping=True)

    @contextmanager
    def lock(self, on_wait: Callable[[], None] = lambda: None) -> Iterator[None]:
        """Holds the detector's lock for as long as the block runs: a second detector
        would judge the same lines again, from windows it holds in its own memory. If
        another detector holds it, calls `on_wait`, then waits for that one to stop."""
        with self.engine.connect() as connection:
            if not connection.scalar(select(func.pg_try_advisory_lock(DETECTOR_LOCK))):
                on_wait()
                connection.scalar(select(func.pg_advisory_lock(DETECTOR_LOCK)))
            connection.commit()
            try:
                yield
            finally:
                # If the database went away, so did the lock (it belongs to the session).
                with suppress(SQLAlchemyError):
                    connection.scalar(select(func.pg_advisory_unlock(DETECTOR_LOCK)))
                    connection.commit()

    def save(
        self,
        scores: Sequence[WindowScore],
        found: Sequence[Anomaly],
        scored_at: datetime,
        training: Sequence[TrainingMinute] = (),
    ) -> int:
        """Stores scored windows, anomalies and what the training needs of whole minutes, in
        one transaction; rows already there are skipped. Returns how many anomalies were
        new."""
        new = 0
        with self.engine.begin() as connection:
            for table, rows in (
                (window_scores, [score_row(score, scored_at) for score in scores]),
                (training_windows, [training_window_row(w) for m in training for w in m.windows]),
                (training_traces, [training_traces_row(t) for m in training for t in m.traces]),
            ):
                for chunk in _chunks(rows):
                    connection.execute(insert(table).values(chunk).on_conflict_do_nothing())
            for chunk in _chunks([anomaly_row(anomaly) for anomaly in found]):
                statement = (
                    insert(anomalies)
                    .values(chunk)
                    .on_conflict_do_nothing(index_elements=["anomaly_id"])
                    .returning(anomalies.c.anomaly_id)
                )
                new += len(connection.execute(statement).all())
        return new

    def last_scores(self, minutes: int) -> list[Scored]:
        """Every service's scores in the last `minutes` that were scored, the latest first."""
        latest = select(window_scores.c.start_at).distinct().order_by(
            window_scores.c.start_at.desc()).limit(minutes).subquery()  # fmt: skip
        query = (
            select(
                window_scores.c.service,
                window_scores.c.start_at.label("start"),
                window_scores.c.score,
                window_scores.c.threshold,
                window_scores.c.model_version,
            )
            .where(window_scores.c.start_at.in_(select(latest.c.start_at)))
            .order_by(window_scores.c.start_at.desc(), window_scores.c.service)
        )
        with self.engine.connect() as connection:
            return [Scored(**row) for row in connection.execute(query).mappings()]

    def last_lines(self, minutes: int) -> list[Written]:
        """Every service's lines in the last `minutes` kept for the training, the latest
        first."""
        latest = select(training_windows.c.start_at).distinct().order_by(
            training_windows.c.start_at.desc()).limit(minutes).subquery()  # fmt: skip
        query = (
            select(
                training_windows.c.service,
                training_windows.c.start_at.label("start"),
                training_windows.c["keys"],
            )
            .where(training_windows.c.start_at.in_(select(latest.c.start_at)))
            .order_by(training_windows.c.start_at.desc(), training_windows.c.service)
        )
        with self.engine.connect() as connection:
            return [
                Written(row["service"], row["start"], row["keys"])
                for row in connection.execute(query).mappings()
            ]

    def save_shadow(self, minutes: Sequence[ShadowMinute]) -> None:
        """Stores what the challengers said; a minute already there is skipped."""
        rows = [asdict(minute) for minute in minutes]
        with self.engine.begin() as connection:
            for chunk in _chunks(rows):
                connection.execute(insert(shadow_minutes).values(chunk).on_conflict_do_nothing())

    def drop_training(self, before: datetime) -> int:
        """Deletes what the training needs of the minutes before `before`, and what the
        challengers said of them. Returns how many minutes that were."""
        with self.engine.begin() as connection:
            old = training_windows.c.start_at < before
            minutes = connection.scalar(
                select(func.count(training_windows.c.start_at.distinct())).where(old)
            )
            connection.execute(delete(training_windows).where(old))
            for table in (training_traces, shadow_minutes):
                connection.execute(delete(table).where(table.c.start_at < before))
        return minutes or 0

    def save_model_events(self, events: Sequence[ModelEvent]) -> None:
        """Stores what happened to the models, in one transaction, in the given order."""
        if not events:
            return
        with self.engine.begin() as connection:
            connection.execute(insert(model_events), [asdict(event) for event in events])

    def unpublished(self, limit: int = CHUNK) -> list[Anomaly]:
        """Anomalies not confirmed by the topic yet, oldest first, at most `limit`."""
        query = (
            select(anomalies)
            .where(anomalies.c.published_at.is_(None))
            .order_by(anomalies.c.detected_at, anomalies.c.anomaly_id)
            .limit(limit)
        )
        with self.engine.connect() as connection:
            return [anomaly_from_row(dict(row)) for row in connection.execute(query).mappings()]

    def mark_published(self, anomaly_ids: Sequence[str], published_at: datetime) -> None:
        with self.engine.begin() as connection:
            for start in range(0, len(anomaly_ids), CHUNK):
                connection.execute(
                    update(anomalies)
                    .where(anomalies.c.anomaly_id.in_(anomaly_ids[start : start + CHUNK]))
                    .values(published_at=published_at)
                )

    def close(self) -> None:
        self.engine.dispose()
