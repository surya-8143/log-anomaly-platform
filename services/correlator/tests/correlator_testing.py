"""Helpers for the correlator's tests: anomalies and progress markers as the detector
sends them, the correlator itself running in a thread, and a fake Discord webhook."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit

from confluent_kafka import Producer

from correlator.config import Settings
from correlator.runner import serve
from py_common import progress
from py_common.contracts import Anomaly, DetectorProgress
from py_common.contracts.anomalies import UnseenKey

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)  # the lines' own time
MINUTE = timedelta(minutes=1)
S = timedelta(seconds=1)
SF, ORDERS, PAYMENTS = "shop-storefront", "shop-orders", "shop-payments"
NOW = datetime(2026, 12, 21, 10, 30, tzinfo=UTC)  # the correlator's clock
DB_ERROR = f"{ORDERS} | error | database error"
FAILED = f"{ORDERS} | error | request completed | POST /orders 503"
DECLINED = f"{PAYMENTS} | warn | payment declined"


def _id(*parts: object) -> str:
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:32]


def window(
    service: str = ORDERS,
    minute: int = 1,
    *,
    lines: int = 40,
    errors: int = 0,
    unseen: Sequence[tuple[str, int]] = (),
    score: float = 12.5,
) -> Anomaly:
    """One service's minute T0 + `minute`, as the detector judged it unusual."""
    start = T0 + minute * MINUTE
    return Anomaly(
        anomaly_id=_id("window", service, start),
        kind="window",
        detected_at=start + MINUTE + 16 * S,
        start=start,
        end=start + MINUTE,
        services=[service],
        trace_id=None,
        score=score,
        threshold=2.5,
        lines=lines,
        errors=errors,
        keys=None,
        unseen=[UnseenKey(key=key, lines=n) for key, n in unseen],
        model="shop_windows",
        model_version=2,
    )


def trace(
    services: Sequence[str] = (SF, ORDERS),
    at: timedelta = 70 * S,
    *,
    errors: int = 0,
    unseen: Sequence[tuple[str, int]] = (),
    trace_id: str | None = None,
) -> Anomaly:
    """One request whose lines ran from T0 + `at` for 13 ms, with an unknown pattern."""
    start = T0 + at
    trace_id = trace_id or _id("trace", start, *services)
    return Anomaly(
        anomaly_id=_id("trace", trace_id),
        kind="trace",
        detected_at=start + 21 * S,
        start=start,
        end=start + timedelta(milliseconds=13),
        services=list(services),
        trace_id=trace_id,
        score=None,
        threshold=None,
        lines=6,
        errors=errors,
        keys=[f"{SF} | info | checkout started"],
        unseen=[UnseenKey(key=key, lines=n) for key, n in unseen],
        model="shop_traces",
        model_version=1,
    )


def marker_json(judged_until: datetime) -> bytes:
    return DetectorProgress(judged_until=judged_until).model_dump_json().encode()


def send(brokers: str, topic: str, *items: Anomaly | datetime) -> None:
    """Anomalies and progress markers (datetimes), in this order, as the detector sends
    them: an anomaly keyed by its first service, a marker with the header kind=progress."""
    producer = Producer({"bootstrap.servers": brokers, "enable.idempotence": True})
    for item in items:
        if isinstance(item, Anomaly):
            producer.produce(
                topic, value=item.model_dump_json().encode(), key=item.services[0].encode()
            )
        else:
            producer.produce(topic, value=marker_json(item), headers=progress.HEADERS)
    assert producer.flush(30) == 0


class RunningCorrelator:
    """The correlator (runner.serve) in a thread for the length of a `with` block, then
    stopped as SIGTERM would stop it. An error that stopped it is kept in `error`."""

    def __init__(self, settings: Settings) -> None:
        self.error: Exception | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, args=(settings,), daemon=True)

    def _serve(self, settings: Settings) -> None:
        try:
            serve(settings, self._stop)
        except Exception as exc:
            self.error = exc

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop.set()
        self._thread.join(timeout=30)
        assert not self._thread.is_alive(), "the correlator did not stop within 30 s"


# ---------------------------------------------------------------- a fake Discord

TOKEN = "fake-token-NEVER-LOGGED"
WEBHOOK_PATH = f"/api/webhooks/123456/{TOKEN}"


@dataclass(frozen=True)
class Posted:
    """One request the fake webhook received."""

    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: dict[str, Any]


@dataclass(frozen=True)
class Answer:
    status: int
    body: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)


class FakeDiscord:
    """An HTTP server on this machine that answers like a Discord webhook: 200 and the
    message, or the answers queued in `answers` first. Use it in a `with` block."""

    def __init__(self) -> None:
        self.posted: list[Posted] = []
        self.answers: list[Answer] = []
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                url = urlsplit(self.path)
                with fake._lock:
                    fake.posted.append(
                        Posted(url.path, parse_qs(url.query), dict(self.headers.items()), body)
                    )
                    answer = fake.answers.pop(0) if fake.answers else Answer(200, {"id": "1"})
                if url.path != WEBHOOK_PATH:
                    answer = Answer(404, {"message": "Unknown Webhook", "code": 10015})
                data = json.dumps(answer.body).encode()
                self.send_response(answer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for name, value in answer.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:  # quiet
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}{WEBHOOK_PATH}"

    def messages(self) -> list[dict[str, Any]]:
        with self._lock:
            return [posted.body for posted in self.posted]

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()
