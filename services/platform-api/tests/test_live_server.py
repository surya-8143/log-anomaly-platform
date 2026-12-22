"""/ws/live as `platform-api serve` serves it: uvicorn with wsproto (ADR 0056), over a real
socket, with a WebSocket client written with wsproto too. Starlette's test client, which
the other live tests use, runs the app in the same process and never touches either."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine
from wsproto import ConnectionType, WSConnection
from wsproto.events import (
    AcceptConnection,
    CloseConnection,
    Event,
    Message,
    Ping,
    Request,
    TextMessage,
)

from api_testing import FakeFeed, log_line
from platform_api.app import create_app
from platform_api.cli import build_server
from platform_api.config import Settings


def a_free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Client:
    """A WebSocket client over a plain socket: just enough for these tests."""

    def __init__(self, port: int) -> None:
        self._socket = socket.create_connection(("127.0.0.1", port), timeout=10)
        self._ws = WSConnection(ConnectionType.CLIENT)
        self._pending: list[Event] = []
        self._socket.sendall(self._ws.send(Request(host=f"127.0.0.1:{port}", target="/ws/live")))
        assert isinstance(self._next(), AcceptConnection)

    def send(self, text: str) -> None:
        self._socket.sendall(self._ws.send(Message(data=text)))

    def frame(self) -> dict[str, Any]:
        text = ""
        while True:
            event = self._next()
            assert isinstance(event, TextMessage), event
            text += event.data
            if event.message_finished:
                loaded: dict[str, Any] = json.loads(text)
                return loaded

    def closed(self) -> int:
        event = self._next()
        assert isinstance(event, CloseConnection), event
        return event.code

    def close(self) -> None:
        self._socket.close()

    def _next(self) -> Event:
        while not self._pending:
            data = self._socket.recv(65_536)
            self._ws.receive_data(data or None)
            for event in self._ws.events():
                if isinstance(event, Ping):
                    self._socket.sendall(self._ws.send(event.response()))
                else:
                    self._pending.append(event)
        return self._pending.pop(0)


@pytest.fixture
def served(settings: Settings, engine: Engine, feed: FakeFeed) -> Iterator[int]:
    """The app on a free port, as serve runs it, with the fake feed; yields the port."""
    settings = settings.model_copy(update={"port": a_free_port()})
    server = build_server(settings, create_app(settings, engine, feed=feed))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.05)
    yield settings.port
    server.should_exit = True
    thread.join(timeout=10)


def test_a_dashboard_signs_in_and_gets_frames_over_a_real_socket(
    served: int, feed: FakeFeed
) -> None:
    with httpx.Client(base_url=f"http://127.0.0.1:{served}", trust_env=False) as http:
        token = http.post("/auth/demo").json()["access_token"]
    client = Client(served)
    try:
        client.send(json.dumps({"type": "auth", "token": token}))
        assert client.frame()["type"] == "ready"
        client.send(json.dumps({"type": "subscribe", "channels": {"logs": {}}}))
        assert client.frame()["type"] == "subscribed"

        feed.push("logs", log_line(message="over the wire"))

        assert client.frame()["data"]["message"] == "over the wire"
    finally:
        client.close()


def test_a_message_too_big_closes_the_socket(served: int) -> None:
    client = Client(served)
    try:
        client.send("x" * 100_000)  # WS_MAX_SIZE is 64 KiB

        assert client.closed() == 1009  # message too big
    finally:
        client.close()
