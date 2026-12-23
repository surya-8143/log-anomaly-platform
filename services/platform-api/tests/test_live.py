"""/api/ws/live (live.py, ADR 0056): a signed-in dashboard gets the frames of the channels it
subscribed to, as its filters say; it signs in with its first message, and the socket
closes when the token expires; one that falls behind is told how many frames it missed,
and where."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from starlette.testclient import WebSocketTestSession

from api_testing import (
    ADMIN,
    ADMIN_PASSWORD,
    JWT_SECRET,
    Clock,
    FakeFeed,
    Logged,
    closed,
    example,
    frame,
    log_line,
)
from platform_api.app import create_app
from platform_api.config import Settings
from platform_api.feed import Item
from platform_api.live import Channels, Missed, Subscriber, _Closing, _send, _serve
from platform_api.tokens import Tokens
from platform_api.users import User
from py_common import progress

MINUTE = timedelta(minutes=1)
ORDERS, PAYMENTS = "shop-orders", "shop-payments"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Quick to give up on a silent dashboard; two dashboards at most."""
    return settings.model_copy(update={"live_sign_in_s": 0.5, "live_max_connections": 2})


def demo_token(client: TestClient) -> str:
    token: str = client.post("/api/auth/demo").json()["access_token"]
    return token


def admin_token(client: TestClient) -> str:
    answer = client.post("/api/auth/login", json={"username": ADMIN, "password": ADMIN_PASSWORD})
    token: str = answer.json()["access_token"]
    return token


@contextmanager
def signed_in(client: TestClient, token: str | None = None) -> Iterator[WebSocketTestSession]:
    # The token first: the API gives a dashboard LIVE_SIGN_IN_S (0.5 s here) from the
    # moment it connects, and a sign-in over HTTP can take longer on a busy CI runner.
    token = token or demo_token(client)
    with client.websocket_connect("/api/ws/live") as socket:
        socket.send_json({"type": "auth", "token": token})
        ready = frame(socket)
        assert ready["type"] == "ready", ready
        yield socket


def subscribe(socket: WebSocketTestSession, **channels: Any) -> dict[str, Any]:
    socket.send_json({"type": "subscribe", "channels": channels})
    answer = frame(socket)
    assert answer["type"] == "subscribed", answer
    return answer


def as_bytes(message: dict[str, Any]) -> bytes:
    return json.dumps(message).encode()


def window(service: str = ORDERS) -> bytes:
    anomaly = example("anomalies", "window-database-errors", services=[service])
    return as_bytes(anomaly)


def test_a_dashboard_gets_the_lines_its_filters_let_through(
    client: TestClient, feed: FakeFeed
) -> None:
    with signed_in(client) as socket:
        answer = subscribe(socket, logs={"service": [ORDERS], "severity": ["error"]})
        assert answer["channels"] == {"logs": {"service": [ORDERS], "severity": ["error"]}}

        feed.push("logs", log_line(PAYMENTS))  # another service
        feed.push("logs", log_line(ORDERS, "info"))  # another severity
        feed.push("logs", log_line(ORDERS, "error", message="the one"))

        got = frame(socket)

    assert got["type"] == "log"
    assert (got["data"]["service"], got["data"]["message"]) == (ORDERS, "the one")
    assert got["data"]["time"] == "2026-12-15T22:04:38.566000Z"  # as the contract writes it


def test_a_trace_filter_follows_one_request(client: TestClient, feed: FakeFeed) -> None:
    trace_id = "0123456789abcdef0123456789abcdef"
    with signed_in(client) as socket:
        subscribe(socket, logs={"trace_id": trace_id})
        feed.push("logs", log_line())  # another request
        feed.push("logs", log_line(trace_id=trace_id))

        assert frame(socket)["data"]["trace_id"] == trace_id


def test_anomalies_and_how_far_the_detector_judged(client: TestClient, feed: FakeFeed) -> None:
    marker = as_bytes(example("anomalies.progress", "after-a-minute"))
    with signed_in(client) as socket:
        subscribe(socket, anomalies={"kind": ["window"], "service": [ORDERS]})
        feed.push("anomalies", as_bytes(example("anomalies", "trace-database-error")))
        feed.push("anomalies", window(PAYMENTS))
        feed.push("anomalies", window(ORDERS))
        feed.push("anomalies", marker, progress.HEADERS)

        anomaly, judged = frame(socket), frame(socket)

    assert (anomaly["type"], anomaly["data"]["kind"]) == ("anomaly", "window")
    assert anomaly["data"]["services"] == [ORDERS]
    assert judged == {"type": "judged", "data": {"judged_until": "2026-12-21T10:03:55.250000Z"}}


def test_incident_events_come_as_the_contract_says(client: TestClient, feed: FakeFeed) -> None:
    event = example("events.live", "opened-orders-database-errors")
    with signed_in(client) as socket:
        subscribe(socket, incidents={})
        feed.push("incidents", as_bytes(event))

        assert frame(socket) == {"type": "incident", "data": event}


def test_nothing_comes_unasked(client: TestClient, feed: FakeFeed) -> None:
    incident = as_bytes(example("events.live", "resolved"))
    with signed_in(client) as socket:
        feed.push("incidents", incident)  # before any subscription
        subscribe(socket, logs={})
        feed.push("incidents", incident)  # a channel it left out
        feed.push("logs", log_line(message="the first it gets"))

        assert frame(socket)["data"]["message"] == "the first it gets"


def test_a_new_subscription_replaces_the_last(client: TestClient, feed: FakeFeed) -> None:
    with signed_in(client) as socket:
        subscribe(socket, logs={"service": [PAYMENTS]})
        subscribe(socket, logs={"service": [ORDERS]})
        feed.push("logs", log_line(PAYMENTS))
        feed.push("logs", log_line(ORDERS))

        assert frame(socket)["data"]["service"] == ORDERS


def test_messages_that_break_their_contract_or_are_not_for_people_are_skipped(
    client: TestClient, feed: FakeFeed
) -> None:
    broken = example("logs.parsed", "payment-failed")
    del broken["template_id"]
    with signed_in(client) as socket:
        subscribe(socket, logs={}, incidents={})
        feed.push("logs", as_bytes(broken))
        feed.push("logs", b"not json")
        feed.push("logs", b'{"latest": "2026-12-21T10:04:59.812Z"}', progress.HEADERS)
        feed.push("incidents", b"{}", [("kind", b"fault")])  # a later kind (ADR 0055)
        feed.push("logs", log_line(message="the good one"))

        assert frame(socket)["data"]["message"] == "the good one"


@pytest.mark.parametrize(
    "first",
    [
        {"type": "subscribe", "channels": {"logs": {}}},
        {"type": "auth", "token": "not-a-token"},
    ],
    ids=["not-auth", "bad-token"],
)
def test_it_needs_a_good_token_first(client: TestClient, first: dict[str, Any]) -> None:
    with client.websocket_connect("/api/ws/live") as socket:
        socket.send_json(first)
        code, reason = closed(socket)

    assert code == 4401
    assert "sign in first" in reason or "not valid or expired" in reason


def test_a_dashboard_that_says_nothing_is_closed(client: TestClient) -> None:
    with client.websocket_connect("/api/ws/live") as socket:
        assert closed(socket, timeout_s=3)[0] == 4401  # after LIVE_SIGN_IN_S


def test_a_refresh_token_is_not_an_access_token(client: TestClient) -> None:
    refresh = client.post("/api/auth/demo").cookies["refresh_token"]
    with client.websocket_connect("/api/ws/live") as socket:
        socket.send_json({"type": "auth", "token": refresh})
        assert closed(socket) == (4401, "access token not valid or expired")


def test_the_socket_closes_when_the_token_expires(client: TestClient, clock: Clock) -> None:
    with signed_in(client) as socket:
        clock.advance(16 * MINUTE)  # access tokens last 15 minutes

        assert closed(socket) == (4401, "access token expired: sign in again")


def test_a_newer_token_keeps_it_open(client: TestClient, feed: FakeFeed, clock: Clock) -> None:
    first = demo_token(client)  # 15 minutes
    # A newer token of the same user. Signed now, at the wall clock (PyJWT checks `iat`
    # by it), so it lasts longer instead.
    tokens = Tokens(JWT_SECRET, access_for=30 * MINUTE, refresh_for=MINUTE)
    newer = tokens.access(tokens.read_access(first))
    with signed_in(client, first) as socket:
        subscribe(socket, logs={})
        socket.send_json({"type": "auth", "token": newer})
        again = frame(socket)
        clock.advance(20 * MINUTE)  # past the first token's expiry
        feed.push("logs", log_line(message="still here"))

        assert frame(socket)["data"]["message"] == "still here"
        clock.advance(11 * MINUTE)  # past the newer one's
        assert closed(socket)[0] == 4401

    assert again["type"] == "ready"
    expires = datetime.fromisoformat(again["expires_at"])
    assert expires > datetime.now(UTC) + 29 * MINUTE


def test_a_token_of_another_user_closes_it(client: TestClient) -> None:
    with signed_in(client) as socket:
        socket.send_json({"type": "auth", "token": admin_token(client)})

        assert closed(socket) == (4401, "a token of another user")


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ("not json", "Invalid JSON"),
        ('{"type": "subscribe", "channels": {"logs": {"servce": []}}}', "channels.logs.servce"),
        ('{"type": "subscribe", "channels": {"traces": {}}}', "channels.traces"),
        ('{"type": "unsubscribe"}', "does not match any of the expected tags"),
    ],
)
def test_a_message_it_cannot_read_is_answered_and_the_socket_stays(
    client: TestClient, feed: FakeFeed, message: str, error: str
) -> None:
    with signed_in(client) as socket:
        socket.send_text(message)
        answer = frame(socket)
        subscribe(socket, logs={})  # still open
        feed.push("logs", log_line())
        assert frame(socket)["type"] == "log"

    assert answer["type"] == "error"
    assert error in answer["message"]


def test_too_many_dashboards_are_told_to_come_back(client: TestClient) -> None:
    with signed_in(client):
        token = demo_token(client)  # before connecting, as signed_in gets it
        with signed_in(client), client.websocket_connect("/api/ws/live") as third:
            third.send_json({"type": "auth", "token": token})
            assert closed(third) == (1013, "too many dashboards: try again later")

        with signed_in(client):  # the second left: there is room again
            pass


def test_the_log_names_the_user_never_the_token(client: TestClient, logged: Logged) -> None:
    token = demo_token(client)
    logged.clear()

    with signed_in(client, token) as socket:
        subscribe(socket, logs={})

    lines = logged.lines()
    live = [line for line in lines if line["msg"].startswith("live ")]
    assert [(line["msg"], line["user"]) for line in live] == [
        ("live connected", "demo"),
        ("live disconnected", "demo"),
    ]
    assert token not in json.dumps(lines)


def test_the_feed_starts_and_stops_with_the_app(settings: Settings, engine: Engine) -> None:
    feed = FakeFeed()
    with TestClient(create_app(settings, engine, feed=feed)):
        feed.push("logs", log_line())  # started: no dashboard, so nobody gets it
        assert not feed.stopped
    assert feed.stopped


# ---------------------------------------------------------------- a dashboard behind


def item(text: str) -> Item:
    return Item("logs", text, services=(ORDERS,))


def subscriber(size: int, expires_in: timedelta = MINUTE) -> Subscriber:
    everything = Channels.model_validate({"logs": {}})
    return Subscriber(User(1, "demo", "viewer"), datetime.now(UTC) + expires_in, size, everything)


def test_a_dashboard_behind_is_told_how_many_it_missed_and_where() -> None:
    async def scenario() -> list[str | Missed]:
        behind = subscriber(size=3)
        for number in range(1, 6):  # 4 and 5 do not fit
            behind.offer(item(f"{number}"))
        assert behind.missed == 2
        taken = [behind.queue.get_nowait(), behind.queue.get_nowait()]  # it reads two
        behind.offer(item("6"))
        while not behind.queue.empty():
            taken.append(behind.queue.get_nowait())
        return taken

    taken = asyncio.run(scenario())

    assert taken == ["1", "2", "3", Missed(2), "6"]


class Socket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(text)


def test_frames_missed_at_the_end_are_told_once_it_has_caught_up() -> None:
    async def scenario() -> list[str]:
        behind = subscriber(size=2, expires_in=timedelta(milliseconds=300))
        for number in range(1, 5):
            behind.offer(item(f"{number}"))  # 3 and 4 do not fit, and nothing comes after
        socket = Socket()
        with pytest.raises(_Closing, match="access token expired"):
            await _send(socket, behind, lambda: datetime.now(UTC))  # type: ignore[arg-type]
        return socket.sent

    assert asyncio.run(scenario()) == ["1", "2", '{"type": "missed", "count": 2}']


def test_missed_frames_are_counted_again_after_each_notice() -> None:
    async def scenario() -> list[str | Missed]:
        behind = subscriber(size=1)
        for text in ("a", "b", "c"):
            behind.offer(item(text))  # b, c missed
        first = [behind.queue.get_nowait()]
        behind.offer(item("d"))  # the notice of 2, then d
        behind.offer(item("e"))  # no room: missed again
        while not behind.queue.empty():
            first.append(behind.queue.get_nowait())
        behind.offer(item("f"))
        first.extend([behind.queue.get_nowait(), behind.queue.get_nowait()])
        return first

    assert asyncio.run(scenario()) == ["a", Missed(2), "d", Missed(1), "f"]


# ---------------------------------------------------------------- sending and receiving

NEEDS: Any = SimpleNamespace(now=lambda: datetime.now(UTC))  # all _serve asks of Services


class Quiet(Socket):
    async def receive_text(self) -> str:
        await asyncio.Event().wait()  # never answers
        raise AssertionError


class Gone(Socket):
    async def receive_text(self) -> str:
        raise WebSocketDisconnect(1000)


def test_cancelled_it_leaves_no_task_running() -> None:
    async def scenario() -> set[asyncio.Task[Any]]:
        serving = asyncio.create_task(_serve(Quiet(), subscriber(size=1), NEEDS))  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        serving.cancel()  # as a server stopping does
        with pytest.raises(asyncio.CancelledError):
            await serving
        return asyncio.all_tasks() - {asyncio.current_task()}

    assert asyncio.run(scenario()) == set()


def test_when_both_end_at_once_the_close_is_raised() -> None:
    async def scenario() -> None:
        expired = subscriber(size=1, expires_in=-MINUTE)
        with pytest.raises(_Closing, match="access token expired"):
            await _serve(Gone(), expired, NEEDS)  # type: ignore[arg-type]

    for _ in range(20):  # the two tasks end in the same round, in no fixed order
        asyncio.run(scenario())


class Leaving(Socket):
    """A dashboard leaving as the server cancels its handler (anyio's cancel scope), the
    cancel coming `steps` turns of the event loop later, as Starlette's test client's
    does (it cancels from another task of its portal)."""

    def __init__(self, scope: anyio.CancelScope, steps: int) -> None:
        super().__init__()
        self.scope, self.steps = scope, steps

    async def receive_text(self) -> str:
        loop = asyncio.get_running_loop()

        def later(steps: int) -> None:
            if steps:
                loop.call_soon(later, steps - 1)
            else:
                self.scope.cancel()

        later(self.steps)
        raise WebSocketDisconnect(1000)


@pytest.mark.parametrize("steps", range(5))
def test_a_cancellation_by_the_server_stays_the_servers(steps: int) -> None:
    """Waiting for the tasks with gather, a cancel 2 or 3 steps later escaped the scope
    every time (a dashboard's session in Starlette's test client then failed)."""

    async def rounds() -> None:
        for _ in range(50):
            with contextlib.suppress(WebSocketDisconnect):  # it ended before the cancel
                with anyio.CancelScope() as scope:
                    await _serve(Leaving(scope, steps), subscriber(size=1), NEEDS)  # type: ignore[arg-type]

    anyio.run(rounds)  # a cancellation escaping the scope fails it
