"""Fault hooks (ADR 0018): behind the token, silent, and failing the way a bug would.

None of these tests needs the database: a fault strikes before the route reaches it.
"""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from orders_testing import log_line, running_shop
from shop_orders.faults import Faults, FaultSettings, leak_loop

TOKEN = "test-token-0123456789abcdef"  # made up for these tests
AUTHORIZED = {"Authorization": f"Bearer {TOKEN}"}
AN_ORDER = "/orders/5b7e1a2c-1f0e-4c4b-9d6e-0a1b2c3d4e5f"


class FakeClock:
    def __init__(self) -> None:
        self.at = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at


def test_the_hooks_are_off_without_a_token() -> None:
    with running_shop(None) as shop:
        answer = shop.http.get("/admin/faults", headers=AUTHORIZED)

        assert answer.status_code == 404
        assert answer.json()["error"] == "not_found"


@pytest.mark.parametrize(
    ("authorization", "reason"),
    [
        (None, "no_token"),
        (f"Basic {TOKEN}", "no_token"),
        ("Bearer", "no_token"),  # the scheme without a token
        ("Bearer wrong-token-0123456789", "wrong_token"),
        (f"Bearer {TOKEN[:20]}", "wrong_token"),
    ],
)
def test_admin_requests_need_the_token(authorization: str | None, reason: str) -> None:
    faults = Faults()
    headers = {"Authorization": authorization} if authorization else {}
    with running_shop(None, faults=faults, fault_token=TOKEN) as shop:
        answer = shop.http.put("/admin/faults", json={"error_rate": 1}, headers=headers)

        assert answer.status_code == 401
        assert answer.json()["error"] == "unauthorized"
        assert answer.headers["www-authenticate"] == 'Bearer realm="shop-admin"'
        line = log_line(shop.lines, msg="admin request refused")
        assert line["level"] == "warn"
        assert line["reason"] == reason
        assert line["path"] == "/admin/faults"
        assert faults.active().error_rate == 0


def test_the_token_is_never_logged() -> None:
    with running_shop(None, fault_token=TOKEN) as shop:
        shop.http.get("/admin/faults", headers=AUTHORIZED)
        shop.http.get("/admin/faults", headers={"Authorization": f"Bearer {TOKEN}x"})
        log_line(shop.lines, msg="admin request refused")

        assert TOKEN not in json.dumps(shop.lines())


@pytest.mark.parametrize(
    "body",
    [
        '{"error_rate": 1.5}',
        '{"error_rate": -0.1}',
        '{"error_rate": "0.3"}',  # a number as text
        '{"latency_ms": 60001}',
        '{"latency_ms": 1.5}',
        '{"leak_mb_per_s": 101}',
        '{"latency_ms": 10, "duration_s": 0}',
        '{"latency": 500}',  # misspelt
        "{latency_ms",
        "",
    ],
)
def test_fault_settings_are_checked(body: str) -> None:
    with running_shop(None, fault_token=TOKEN) as shop:
        answer = shop.http.put("/admin/faults", content=body, headers=AUTHORIZED)

        assert answer.status_code == 400
        assert answer.json()["error"] == "invalid_request"


def test_admin_requests_are_silent() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with running_shop(None, tracer_provider=provider, fault_token=TOKEN) as shop:
        shop.http.put("/admin/faults", json={"latency_ms": 1}, headers=AUTHORIZED)
        shop.http.get("/admin/faults", headers=AUTHORIZED)
        shop.http.get("/admin/unknown", headers=AUTHORIZED)
        shop.http.delete("/admin/faults", headers=AUTHORIZED)
        shop.http.get("/healthz")  # a request that is logged, to wait for
        log_line(shop.lines, msg="request completed")
        metrics = shop.http.get("/metrics").text

        requests = [line for line in shop.lines() if "request_id" in line]
        assert [line["route"] for line in requests] == ["/healthz"]
        assert "/admin" not in metrics
    assert [span.name for span in exporter.get_finished_spans()] == ["GET /healthz"]


def test_an_error_fault_looks_like_a_bug() -> None:
    with running_shop(None, fault_token=TOKEN) as shop:
        state = shop.http.put("/admin/faults", json={"error_rate": 1}, headers=AUTHORIZED)
        assert state.json()["error_rate"] == 1

        answer = shop.http.get(AN_ORDER)

        assert answer.status_code == 500
        assert answer.json()["error"] == "internal"
        failed = log_line(shop.lines, msg="unexpected error")
        assert failed["err"]["message"] == "injected error (fault hook)"
        completed = log_line(shop.lines, msg="request completed", status_code=500)
        assert completed["route"] == "/orders/{order_id}"  # the route, as a real bug's
        assert completed["level"] == "error"
        assert shop.http.get("/healthz").status_code == 200  # probes are not hit


@pytest.mark.parametrize(
    ("error_rate", "draw", "hit"),
    [(0.3, 0.29, True), (0.3, 0.31, False), (0, 0, False)],  # off, even for the lowest draw
)
def test_an_error_fault_hits_its_share_of_requests(
    error_rate: float, draw: float, hit: bool
) -> None:
    faults = Faults(draw=lambda: draw)
    faults.apply(FaultSettings(error_rate=error_rate))
    with running_shop(None, faults=faults, fault_token=TOKEN, db_timeout_ms=200) as shop:
        status = shop.http.get(AN_ORDER).status_code

    # Past the fault, the request reaches the database, which is missing here: 503, or
    # 504 on Windows, where a refused connection is retried until the timeout.
    assert status == 500 if hit else status in (503, 504)


def test_a_latency_fault_slows_the_shop_not_the_probe() -> None:
    with running_shop(None, fault_token=TOKEN) as shop:
        settings = {"latency_ms": 200, "error_rate": 1}  # the error: no database needed
        shop.http.put("/admin/faults", json=settings, headers=AUTHORIZED)

        started = time.perf_counter()
        shop.http.get(AN_ORDER)
        slow = time.perf_counter() - started
        started = time.perf_counter()
        shop.http.get("/healthz")
        probe = time.perf_counter() - started

        assert slow >= 0.18
        assert probe < 0.15


def test_faults_switch_off_when_their_time_is_up() -> None:
    clock = FakeClock()
    faults = Faults(now=clock)
    with running_shop(None, faults=faults, fault_token=TOKEN) as shop:
        settings = {"error_rate": 1, "leak_mb_per_s": 1, "duration_s": 60}
        state = shop.http.put("/admin/faults", json=settings, headers=AUTHORIZED).json()
        assert state["expires_at"] == "2026-12-15T10:01:00.000Z"
        faults.grow()

        clock.at += timedelta(seconds=60)

        state = shop.http.get("/admin/faults", headers=AUTHORIZED).json()
        assert state == ALL_OFF


def test_a_leak_grows_up_to_the_cap_and_is_freed() -> None:
    faults = Faults(leak_cap_mb=5)
    with running_shop(None, faults=faults, fault_token=TOKEN) as shop:
        shop.http.put("/admin/faults", json={"leak_mb_per_s": 2}, headers=AUTHORIZED)

        leaked = []
        for _ in range(4):
            faults.grow()  # what the leak loop does every second
            leaked.append(shop.http.get("/admin/faults", headers=AUTHORIZED).json()["leaked_mb"])
        cleared = shop.http.delete("/admin/faults", headers=AUTHORIZED).json()

        assert leaked == [2, 4, 5, 5]
        assert cleared == ALL_OFF


class FaultsThatReportTheCap(Faults):
    """Faults that set `at_cap` once the leak reaches its cap, so a test can wait for it."""

    def __init__(self, leak_cap_mb: int) -> None:
        super().__init__(leak_cap_mb=leak_cap_mb)
        self.at_cap = asyncio.Event()

    def grow(self) -> None:
        super().grow()
        if self.state()["leaked_mb"] >= self.leak_cap_mb:
            self.at_cap.set()


def test_the_leak_loop_grows_the_leak_until_cancelled() -> None:
    faults = FaultsThatReportTheCap(leak_cap_mb=3)
    faults.apply(FaultSettings(leak_mb_per_s=1))

    async def leak_to_the_cap() -> None:
        # Every millisecond instead of every second; still 1 MB a step.
        loop = asyncio.create_task(leak_loop(faults, every_s=0.001))
        await faults.at_cap.wait()
        loop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loop

    asyncio.run(asyncio.wait_for(leak_to_the_cap(), timeout=5))

    assert faults.state()["leaked_mb"] == 3


def test_a_fault_body_over_64_kb_is_refused() -> None:
    body = json.dumps({"latency_ms": 10, "padding": "x" * 70_000})
    with running_shop(None, fault_token=TOKEN) as shop:
        answer = shop.http.put("/admin/faults", content=body, headers=AUTHORIZED)

        assert answer.status_code == 400
        assert answer.json() == {
            "error": "invalid_request",
            "message": "the body is larger than 64 KB",
        }
        assert shop.http.get("/admin/faults", headers=AUTHORIZED).json() == ALL_OFF


def test_a_crash_answers_then_ends_the_process() -> None:
    exits: list[int] = []
    faults = Faults(exit_process=exits.append)
    with running_shop(None, faults=faults, fault_token=TOKEN) as shop:
        answer = shop.http.post("/admin/crash", headers=AUTHORIZED)

        assert answer.status_code == 202
        assert answer.json() == {"status": "crashing"}
        deadline = time.monotonic() + 2
        while not exits and time.monotonic() < deadline:
            time.sleep(0.01)
        assert exits == [1]
        assert not [line for line in shop.lines() if "request_id" in line]  # not a word


ALL_OFF: dict[str, Any] = {
    "error_rate": 0,
    "latency_ms": 0,
    "leak_mb_per_s": 0,
    "leaked_mb": 0,
    "expires_at": None,
}
