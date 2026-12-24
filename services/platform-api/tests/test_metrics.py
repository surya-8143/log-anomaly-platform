"""Prometheus metrics (ADR 0059): ADR 0017's request histogram by method, route template
and status code, the rate limits' refusals, the live feed; served on METRICS_PORT, apart
from the API."""

import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from api_testing import FakeFeed, example, log_line
from platform_api.cli import start_metrics
from platform_api.config import Settings
from platform_api.feed import CHANNELS, Item, read
from platform_api.live import Channels, Subscriber
from platform_api.users import User

REQUESTS = 3
ANSWERED = "http_server_request_duration_seconds_count"


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def counted(name: str, **labels: str) -> Callable[[], float]:
    """How much the sample grew since this was called."""
    before = sample(name, **labels)
    return lambda: sample(name, **labels) - before


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"requests_per_minute": REQUESTS})


def test_requests_are_timed_by_route_template_never_the_path(viewer: TestClient) -> None:
    labels = {"method": "GET", "route": "/api/incidents/{incident_id}", "status_code": "404"}
    answered = counted(ANSWERED, **labels)
    took = counted("http_server_request_duration_seconds_sum", **labels)

    viewer.get("/api/incidents/" + "1" * 32)
    viewer.get("/api/incidents/" + "2" * 32)

    assert answered() == 2
    assert took() > 0
    path = {**labels, "route": "/api/incidents/" + "1" * 32}
    assert sample(ANSWERED, **path) == 0


def test_paths_no_route_has_share_one_label(client: TestClient) -> None:
    unrouted = counted(ANSWERED, method="GET", route="", status_code="404")

    client.get("/nope/1")
    client.get("/nope/2")

    assert unrouted() == 2
    assert sample(ANSWERED, method="GET", route="/nope/1", status_code="404") == 0


def test_a_method_the_route_has_not_is_labelled_with_the_route(client: TestClient) -> None:
    refused = counted(ANSWERED, method="DELETE", route="/healthz", status_code="405")

    client.delete("/healthz")

    assert refused() == 1


def test_a_made_up_method_is_counted_as_other(client: TestClient) -> None:
    other = counted(ANSWERED, method="_OTHER", route="/healthz", status_code="405")

    client.request("BREW", "/healthz")

    assert other() == 1
    assert sample(ANSWERED, method="BREW", route="/healthz", status_code="405") == 0


def test_a_failure_is_counted_as_a_500(client: TestClient) -> None:
    app = cast(FastAPI, client.app)

    @app.get("/probe/fails")
    def fails() -> None:
        raise RuntimeError("a bug")

    failed = counted(ANSWERED, method="GET", route="/probe/fails", status_code="500")
    with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as plain:
        plain.get("/probe/fails")

    assert failed() == 1


def test_a_rate_limits_refusal_is_counted_both_ways(viewer: TestClient) -> None:
    # Refused before routing, so no route template: the empty route, as for a 404.
    refused = counted(ANSWERED, method="GET", route="", status_code="429")
    limited = counted("platform_api_rate_limited_total", limit="requests")

    for _ in range(REQUESTS + 2):
        viewer.get("/api/anomalies")

    assert (refused(), limited()) == (2, 2)


def test_the_websocket_is_not_a_request(client: TestClient) -> None:
    dashboards = sample("platform_api_live_dashboards")
    token = client.post("/api/auth/demo").json()["access_token"]

    with client.websocket_connect("/api/ws/live") as socket_:
        socket_.send_json({"type": "auth", "token": token})
        assert socket_.receive_json()["type"] == "ready"
        assert sample("platform_api_live_dashboards") == dashboards + 1

    assert sample("platform_api_live_dashboards") == dashboards
    assert sample(ANSWERED, method="GET", route="/api/ws/live", status_code="200") == 0


def test_the_live_feeds_messages_are_counted_by_outcome(feed: FakeFeed) -> None:
    framed = counted("platform_api_live_messages_total", channel="logs", outcome="framed")
    broken = counted("platform_api_live_messages_total", channel="logs", outcome="broken")
    skipped = counted("platform_api_live_messages_total", channel="incidents", outcome="skipped")

    read("logs", log_line(), None)
    read("logs", b"not json", None)
    read("incidents", example("events.live", "resolved").__str__().encode(), [("kind", b"later")])

    assert (framed(), broken(), skipped()) == (1, 1, 1)


@pytest.mark.parametrize("channel", CHANNELS)
def test_broken_messages_are_counted_from_0(channel: str) -> None:
    """The alert MessagesBroken looks for an increase (observability/prometheus/alerts.yml): a
    number that is not there before the first one does not increase when it comes."""
    labels = {"channel": channel, "outcome": "broken"}
    assert REGISTRY.get_sample_value("platform_api_live_messages_total", labels) is not None


def test_frames_dropped_for_a_dashboard_behind_are_counted() -> None:
    missed = counted("platform_api_live_missed_frames_total")
    behind = Subscriber(
        User(1, "demo", "viewer"),
        datetime.now(UTC) + timedelta(minutes=1),
        size=10,
        channels=Channels.model_validate({"logs": {}}),
    )

    for number in range(13):
        behind.offer(Item("logs", f"{number}", services=("shop-orders",)))

    assert missed() == 3


def a_free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_the_metrics_are_served_on_a_port_of_their_own(settings: Settings) -> None:
    port = a_free_port()
    server, thread = start_metrics(settings.model_copy(update={"metrics_port": port}))
    try:
        answer = httpx.get(f"http://127.0.0.1:{port}/metrics", trust_env=False, timeout=10)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)

    assert answer.status_code == 200
    assert "http_server_request_duration_seconds" in answer.text
    assert "platform_api_live_dashboards" in answer.text
