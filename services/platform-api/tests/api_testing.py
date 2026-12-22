"""Test helpers for platform-api: the API's role and the URL it logs in with, the other
services' rows the API reads, fakes of MLflow's and chaos-controller's HTTP APIs, a
clock that tests move, a fake live feed with a WebSocket reader that cannot hang, the
log lines a test makes, and the errors the API answers.

Imported by name from the tests (the root pyproject adds this folder to pytest's path).
"""

import io
import json
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar
from uuid import uuid4

import anyio
import httpx
from confluent_kafka import Producer
from sqlalchemy import Table, create_engine, make_url
from starlette.testclient import WebSocketTestSession

from ingestor_testing import Kafka
from log_ingestor.events import LogEvent
from log_ingestor.store import Store as IngestorStore
from platform_api.config import SERVICE
from platform_api.feed import Channel, Headers, Item, read
from py_common import progress
from py_common.logs import configure_logging

ROLE = "platform_api"
PASSWORD = "platform-api-test"
# The app's: the token signing secret, and the admin account the `client` fixture makes.
JWT_SECRET = secrets.token_urlsafe(48)  # a new one each test run
ADMIN = "admin"
ADMIN_PASSWORD = "the admin test password"
# HTTPS, so that test clients keep and send the Secure refresh cookie, as a browser does.
BASE_URL = "https://testserver"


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


# ------------------------------------------------------------------ MLflow


def registered_model(
    name: str, aliases: Mapping[str, int] | None = None, *, updated_ms: int = 1797808980205
) -> dict[str, Any]:
    """A registered model as MLflow's search answers it (no aliases: no key at all)."""
    found: dict[str, Any] = {
        "name": name,
        "creation_timestamp": updated_ms - 1_000,
        "last_updated_timestamp": updated_ms,
        "description": f"The {name} model.",
    }
    if aliases:
        found["aliases"] = [
            {"alias": alias, "version": str(version)} for alias, version in aliases.items()
        ]
    return found


def model_version(
    name: str, version: int, tags: Mapping[str, str], *, created_ms: int = 1797808965507
) -> dict[str, Any]:
    """A model version as MLflow's search answers it: numbers as strings, tags as pairs."""
    return {
        "name": name,
        "version": str(version),
        "creation_timestamp": created_ms,
        "last_updated_timestamp": created_ms,
        "current_stage": "None",
        "description": f"{name} version {version}.",
        "source": f"runs:/run{version}/model",
        "run_id": f"run{version}",
        "status": "READY",
        "tags": [{"key": key, "value": value} for key, value in tags.items()],
    }


class FakeMlflow:
    """MLflow's REST API, for the two searches the API makes: it answers from `models`
    and `versions` (MLflow's own JSON), at most `page` rows at a time, as MLflow pages
    them. `down` makes every call fail to connect; `status` answers every call with it."""

    SEARCHES: ClassVar[dict[str, tuple[str, str]]] = {
        "/api/2.0/mlflow/registered-models/search": ("models", "registered_models"),
        "/api/2.0/mlflow/model-versions/search": ("versions", "model_versions"),
    }

    def __init__(self) -> None:
        self.models: list[dict[str, Any]] = []
        self.versions: list[dict[str, Any]] = []
        self.page = 1_000
        self.down = False
        self.status = 200
        self.calls: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error_code": "INTERNAL_ERROR"})
        attribute, key = self.SEARCHES[request.url.path]
        rows: list[dict[str, Any]] = getattr(self, attribute)
        start = int(request.url.params.get("page_token", "0"))
        size = min(self.page, int(request.url.params["max_results"]))
        body: dict[str, Any] = {key: rows[start : start + size]}
        if start + size < len(rows):
            body["next_page_token"] = str(start + size)
        return httpx.Response(200, json=body)


# ------------------------------------------------------------------ chaos-controller

FAULT_TOKEN = secrets.token_urlsafe(24)  # the fake controller's, a new one each run
SCENARIOS = [
    {
        "name": "db_outage",
        "target": "orders-db",
        "description": "shop-orders loses its database (Toxiproxy)",
        "duration_s": 60,
        "params": {},
    },
    {
        "name": "slow_payments",
        "target": "shop-payments",
        "description": "every payment is slow (fault hook)",
        "duration_s": 120,
        "params": {"latency_ms": 2000},
    },
]


def fault_json(fault_id: int, scenario: str = "db_outage", **fields: Any) -> dict[str, Any]:
    """A fault as chaos-controller answers it: times in ISO 8601, with milliseconds."""
    found: dict[str, Any] = {
        "id": fault_id,
        "scenario": scenario,
        "target": "orders-db",
        "params": {},
        "duration_s": 60,
        "requested_at": "2026-12-21T10:00:00.000+00:00",
        "started_at": "2026-12-21T10:00:00.250+00:00",
        "planned_end": "2026-12-21T10:01:00.250+00:00",
        "ended_at": None,
        "status": "running",
        "error": None,
        "campaign_id": None,
    }
    return {**found, **fields}


def fault_row(
    fault_id: int, start: datetime, scenario: str = "db_outage", **fields: Any
) -> dict[str, Any]:
    """A row of chaos.faults."""
    return {
        "id": fault_id,
        "scenario": scenario,
        "target": "orders-db",
        "params": {},
        "duration_s": 60,
        "requested_at": start,
        "started_at": start + timedelta(seconds=0.25),
        "planned_end": start + timedelta(seconds=60.25),
        "ended_at": start + timedelta(seconds=60.3),
        "status": "ended",
        "error": None,
        "campaign_id": None,
        **fields,
    }


class FakeController:
    """chaos-controller's HTTP API, for the three calls the API makes. It checks the token
    as the real one does, gives each fault the next of `next_id`, and remembers what it
    was asked. `down` makes every call fail to connect; `refuse` answers every call with
    (status, error code); `slow_s` makes starting a fault take that long."""

    def __init__(self) -> None:
        self.next_id = 1
        self.down = False
        self.refuse: tuple[int, str] | None = None
        self.slow_s = 0.0
        self.started: list[dict[str, Any]] = []
        self.stopped: list[int] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if request.headers.get("authorization") != f"Bearer {FAULT_TOKEN}":
            return httpx.Response(401, json={"error": "unauthorized", "message": "send a token"})
        if self.refuse is not None:
            status, code = self.refuse
            return httpx.Response(status, json={"error": code, "message": f"{code}, as asked"})
        path = request.url.path
        if (request.method, path) == ("GET", "/scenarios"):
            return httpx.Response(200, json=SCENARIOS)
        if (request.method, path) == ("POST", "/faults"):
            body = json.loads(request.content)
            if body["scenario"] not in {scenario["name"] for scenario in SCENARIOS}:
                return httpx.Response(400, json={"error": "unknown_scenario", "message": "no"})
            time.sleep(self.slow_s)
            self.started.append(body)
            fault_id, self.next_id = self.next_id, self.next_id + 1
            duration_s = body.get("duration_s", 60)
            return httpx.Response(
                201, json=fault_json(fault_id, body["scenario"], duration_s=duration_s)
            )
        if request.method == "POST" and path.endswith("/stop"):
            fault_id = int(path.split("/")[2])
            self.stopped.append(fault_id)
            return httpx.Response(200, json=fault_json(fault_id, status="stopped"))
        return httpx.Response(404, json={"error": "not_found", "message": path})


class Clock:
    """The wall clock, ahead by `ahead`: a test jumps forward in time with `advance`."""

    def __init__(self) -> None:
        self.ahead = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.ahead

    def advance(self, by: timedelta) -> None:
        self.ahead += by


# ------------------------------------------------------------------ the live feed

CONTRACT_EXAMPLES = Path(__file__).resolve().parents[3] / "contracts" / "examples"


def example(topic: str, name: str, **changes: Any) -> dict[str, Any]:
    """A valid example message of a topic (contracts/examples), with changes."""
    path = CONTRACT_EXAMPLES / topic / "valid" / f"{name}.json"
    message: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return {**message, **changes}


def log_line(service: str = "shop-orders", severity: str | None = "error", **changes: Any) -> bytes:
    """A line of logs.parsed, as log-ingestor writes it."""
    line = example("logs.parsed", "payment-failed", service=service, severity=severity, **changes)
    return json.dumps(line).encode()


class FakeFeed:
    """The live feed's Kafka side, faked: `push` hands the app a message as its topic
    carries it, read by feed.read as the real feed reads it."""

    def __init__(self) -> None:
        self._deliver: Callable[[Item], None] | None = None
        self.stopped = False

    def start(self, deliver: Callable[[Item], None]) -> None:
        self._deliver = deliver

    def stop(self) -> None:
        self.stopped = True

    def reading(self) -> bool:
        return self._deliver is not None and not self.stopped

    def push(self, channel: Channel, value: bytes, headers: Headers | None = None) -> None:
        assert self._deliver is not None, "the app has not started"
        item = read(channel, value, headers)
        if item is not None:
            self._deliver(item)


def example_bytes(topic: str, name: str) -> bytes:
    """A contract example (contracts/examples/<topic>/valid/<name>.json), as Kafka holds it."""
    return json.dumps(example(topic, name)).encode()


@dataclass(frozen=True)
class Topics:
    """The live feed's topics, of their own for one test (the `topics` fixture)."""

    logs: str
    anomalies: str
    incidents: str

    def of(self) -> dict[Channel, str]:
        return {"logs": self.logs, "anomalies": self.anomalies, "incidents": self.incidents}


def produce(
    kafka: Kafka, topic: str, value: bytes, headers: list[tuple[str, progress.Value]] | None = None
) -> None:
    producer = Producer({"bootstrap.servers": kafka.brokers})
    producer.produce(topic, value=value, headers=headers)
    assert producer.flush(30) == 0


def received(socket: WebSocketTestSession, timeout_s: float = 5.0) -> dict[str, Any]:
    """The next ASGI message the app sent the socket: a frame or the close. Within
    `timeout_s`, so that a frame that never comes fails the test instead of hanging it
    (Starlette's own receive waits for ever)."""

    async def within() -> dict[str, Any]:
        with anyio.fail_after(timeout_s):
            return dict(await socket._send_rx.receive())

    return socket.portal.call(within)


def frame(socket: WebSocketTestSession, timeout_s: float = 5.0) -> dict[str, Any]:
    """The next frame, as JSON; fails on a close."""
    message = received(socket, timeout_s)
    assert message["type"] == "websocket.send", message
    loaded: dict[str, Any] = json.loads(message["text"])
    return loaded


def closed(socket: WebSocketTestSession, timeout_s: float = 5.0) -> tuple[int, str]:
    """The close's code and reason; fails on a frame."""
    message = received(socket, timeout_s)
    assert message["type"] == "websocket.close", message
    return message["code"], message.get("reason", "")


# ------------------------------------------------------------------ log lines


class Logged:
    """The API's log lines from now on, written to a buffer of their own (the `logged`
    fixture). Not capsys: configure_logging under capsys leaves the handler writing to
    capsys's stream, which is closed after the test, so a later line fails, a server
    thread's too."""

    def __init__(self) -> None:
        self._stream = io.StringIO()
        configure_logging(SERVICE, stream=self._stream)

    @property
    def text(self) -> str:
        return self._stream.getvalue()

    def lines(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.text.splitlines()]

    def clear(self) -> None:
        self._stream.seek(0)
        self._stream.truncate()

    @staticmethod
    def stop() -> None:
        """Back to stdout, as the service writes."""
        configure_logging(SERVICE)


class Ticks:
    """A monotonic clock that stands still until a test moves it (the rate limits')."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ------------------------------------------------------------------ errors

# RFC 9110's names for the statuses the tests see (ADR 0057).
TITLES = {
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    422: "Unprocessable Content",
    429: "Too Many Requests",
    500: "Internal Server Error",
    503: "Service Unavailable",
}


def problem(status: int, detail: str) -> dict[str, Any]:
    """An error's body, as RFC 9457 has it."""
    return {"type": "about:blank", "title": TITLES[status], "status": status, "detail": detail}
