"""The detector's tables in platform-db, in their own schema, `detector` (ADR 0036).

- **window_scores:** every window the detector scored, one row per service and minute,
  alerting or not: the dashboard draws scores over time from it, and the evaluation
  (task 5.6) can try other thresholds without running the detector again.
- **anomalies:** every anomaly, as sent on the `anomalies` topic (its contract,
  ``contracts/anomalies.schema.json``), one row per anomaly ID.

Rows are written once: a verdict made again after a restart (the same window, or the
same anomaly ID) is skipped. Each service migrates only its own schema (its Alembic
version table is there too), so these tables never touch log-ingestor's or
chaos-controller's.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, insert

from detector.detect import WindowScore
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
    CheckConstraint("kind IN ('window', 'trace')", name="kind"),
    Index(None, "start_at"),
)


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


CHUNK = 1_000  # rows per INSERT: Postgres takes at most 65,535 values in one statement


def _chunks(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    return [rows[i : i + CHUNK] for i in range(0, len(rows), CHUNK)]


class Store:
    """The detector's writes to platform-db."""

    def __init__(self, database_url: str) -> None:
        self.engine = create_engine(database_url, pool_pre_ping=True)

    def save(
        self, scores: Sequence[WindowScore], found: Sequence[Anomaly], scored_at: datetime
    ) -> int:
        """Stores scored windows and anomalies in one transaction; rows already there are
        skipped. Returns how many anomalies were new."""
        new = 0
        with self.engine.begin() as connection:
            for chunk in _chunks([score_row(score, scored_at) for score in scores]):
                connection.execute(insert(window_scores).values(chunk).on_conflict_do_nothing())
            for chunk in _chunks([anomaly_row(anomaly) for anomaly in found]):
                statement = (
                    insert(anomalies)
                    .values(chunk)
                    .on_conflict_do_nothing(index_elements=["anomaly_id"])
                    .returning(anomalies.c.anomaly_id)
                )
                new += len(connection.execute(statement).all())
        return new

    def close(self) -> None:
        self.engine.dispose()
