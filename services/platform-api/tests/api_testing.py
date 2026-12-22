"""Test helpers for platform-api: the API's role and the URL it logs in with, and the
other services' rows the API reads.

Imported by name from the tests (the root pyproject adds this folder to pytest's path).
"""

import secrets
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import Table, create_engine, make_url

from log_ingestor.events import LogEvent
from log_ingestor.store import Store as IngestorStore

ROLE = "platform_api"
PASSWORD = "platform-api-test"
# The app's: the token signing secret, and the admin account the `client` fixture makes.
JWT_SECRET = secrets.token_urlsafe(48)  # a new one each test run
ADMIN = "admin"
ADMIN_PASSWORD = "the admin test password"


def as_role(url: str, password: str = PASSWORD) -> str:
    """`url` (platform-db's owner's) logging in as the API's role instead."""
    own = make_url(url).set(username=ROLE, password=password)
    return own.render_as_string(hide_password=False)


# ------------------------------------------------------------------ other services' rows

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)  # a minute's start, in the lines' time
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def at(minutes: float) -> datetime:
    """`minutes` after T0."""
    return T0 + timedelta(minutes=minutes)


def iso(time: datetime) -> str:
    """A time as the API writes it: in UTC, with Z."""
    return time.astimezone(UTC).isoformat().replace("+00:00", "Z")


def line(
    time: datetime,
    service: str = "shop-orders",
    message: str = "order placed",
    *,
    template_id: int = 1,
    severity: str | None = "info",
    trace_id: str | None = None,
    **attributes: Any,
) -> tuple[LogEvent, int]:
    """A log line and its template's ID, as log-ingestor stores them."""
    event = LogEvent(
        event_id=uuid4().hex,
        time_unix_nano=(time - _EPOCH) // timedelta(microseconds=1) * 1_000,
        service=service,
        severity=severity,
        message=message,
        attributes=attributes,
        trace_id=trace_id,
        span_id=None if trace_id is None else trace_id[:16],
        stream="stdout",
    )
    return event, template_id


def score(
    start: datetime,
    service: str = "shop-orders",
    value: float = 0.1,
    *,
    threshold: float = 0.5,
    lines: int = 10,
    errors: int = 0,
) -> dict[str, Any]:
    """A row of detector.window_scores: one service's minute."""
    return {
        "start_at": start,
        "service": service,
        "end_at": start + timedelta(minutes=1),
        "score": value,
        "threshold": threshold,
        "alert": value >= threshold,
        "lines": lines,
        "errors": errors,
        "model_version": 3,
        "scored_at": start + timedelta(seconds=90),
    }


def anomaly(
    anomaly_id: str,
    start: datetime,
    *,
    kind: str = "window",
    services: Sequence[str] = ("shop-orders",),
    trace_id: str | None = None,
) -> dict[str, Any]:
    """A row of detector.anomalies."""
    window = kind == "window"
    return {
        "anomaly_id": anomaly_id,
        "kind": kind,
        "detected_at": start + timedelta(seconds=90),
        "start_at": start,
        "end_at": start + timedelta(minutes=1 if window else 0.01),
        "services": list(services),
        "trace_id": trace_id,
        "score": 0.9 if window else None,
        "threshold": 0.5 if window else None,
        "lines": 12,
        "errors": 3,
        "keys": None if window else ["k1", "k2"],
        "unseen": [{"key": "k2", "lines": 2}],
        "model": "shop_windows" if window else "shop_traces",
        "model_version": 3,
    }


def incident(
    incident_id: str,
    started: datetime,
    last_end: datetime,
    *,
    status: str = "resolved",
    severity: str = "minor",
    services: Sequence[str] = ("shop-orders",),
    sample_traces: Sequence[str] = (),
) -> dict[str, Any]:
    """A row of incidents.incidents."""
    return {
        "incident_id": incident_id,
        "status": status,
        "severity": severity,
        "started_at": started,
        "last_end_at": last_end,
        "detected_at": started + timedelta(seconds=90),
        "opened_at": started + timedelta(seconds=91),
        "resolved_at": None if status == "open" else last_end + timedelta(minutes=5),
        "services": list(services),
        "silent_services": [],
        "error_services": list(services[:1]),
        "windows": 2,
        "traces": len(sample_traces),
        "unseen": [{"key": "k2", "lines": 4}],
        "sample_traces": list(sample_traces),
    }


class Rows:
    """Writes other services' rows to platform-db, as its owner, with those services' own
    tables and code: what log-ingestor, the detector and the correlator would write."""

    def __init__(self, owner_url: str) -> None:
        self._engine = create_engine(owner_url)
        self._ingestor = IngestorStore(owner_url)

    def logs(self, *lines: tuple[LogEvent, int], templates: Mapping[int, str]) -> None:
        self._ingestor.save_batch(list(lines), dict(templates), None)

    def add(self, table: Table, *rows: Mapping[str, Any]) -> None:
        """Inserts the rows in one transaction, one at a time: a many-row insert would take
        its columns from the first row, and drop what the others have besides."""
        with self._engine.begin() as connection:
            for row in rows:
                connection.execute(table.insert().values(**row))

    def close(self) -> None:
        self._ingestor.close()
        self._engine.dispose()
