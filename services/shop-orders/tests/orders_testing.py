"""Test helpers for shop-orders: a real Postgres behind Toxiproxy, a fake shop-payments,
and the app with its log lines captured.

Imported by name from the tests (the root pyproject adds this folder to pytest's path).
"""

import contextlib
import inspect
import io
import json
import os
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from sqlalchemy import create_engine, text
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.config import testcontainers_config
from testcontainers.core.container import DockerContainer
from testcontainers.core.docker_client import DockerClient
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import HttpWaitStrategy

from py_common.logs import configure_logging
from shop_orders.app import create_app
from shop_orders.cli import bind, build_server, migrate
from shop_orders.config import SERVICE, Settings
from shop_orders.faults import Faults

POSTGRES_IMAGE = "postgres:17-alpine"  # the same image as Compose's databases
TOXIPROXY_IMAGE = "ghcr.io/shopify/toxiproxy:2.13.0"
# The container that removes the test containers even when pytest is killed. The version
# already on the laptop; testcontainers' default (0.8.1) would be another download.
testcontainers_config.ryuk_image = "testcontainers/ryuk:0.14.0"

PROXY = "orders-db"
PROXY_PORT = 8666  # where Toxiproxy listens for the database, inside its container
API_PORT = 8474  # Toxiproxy's API
PAYMENTS_URL = "http://payments.test"  # never resolved: the fake answers in-process
# For tests that never reach the database: nothing listens on port 1.
NO_DATABASE_URL = "postgresql+psycopg://orders:unused@127.0.0.1:1/orders"

LogLines = Callable[[], list[dict[str, Any]]]


# ---------------------------------------------------------------- database
@dataclass(frozen=True)
class Toxiproxy:
    """Faults between shop-orders and Postgres, through Toxiproxy's API."""

    api: str

    def cut(self) -> None:
        """Close the proxy: every connection to the database fails, as if Postgres were down."""
        response = httpx.post(f"{self.api}/proxies/{PROXY}", json={"enabled": False})
        response.raise_for_status()

    def slow_down(self, latency_ms: int) -> None:
        """Delay everything the database sends back by `latency_ms`."""
        toxic = {
            "name": "latency",
            "type": "latency",
            "stream": "downstream",
            "attributes": {"latency": latency_ms},
        }
        httpx.post(f"{self.api}/proxies/{PROXY}/toxics", json=toxic).raise_for_status()

    def reset(self) -> None:
        """Open every proxy again and remove every fault."""
        httpx.post(f"{self.api}/reset").raise_for_status()


@dataclass(frozen=True)
class Database:
    url: str  # through Toxiproxy, like the service in Compose
    toxiproxy: Toxiproxy

    def scalar(self, sql: str, **params: Any) -> Any:
        engine = create_engine(self.url)
        try:
            with engine.connect() as connection:
                return connection.execute(text(sql), params).scalar_one_or_none()
        finally:
            engine.dispose()

    def clear(self) -> None:
        engine = create_engine(self.url)
        try:
            with engine.begin() as connection:
                connection.execute(text("TRUNCATE orders CASCADE"))
        finally:
            engine.dispose()


def require_docker() -> None:
    """Skip without Docker on the laptop; fail in CI, where the tests must run."""
    try:
        DockerClient().client.ping()
    except Exception as exc:
        if os.environ.get("CI"):
            pytest.fail(f"the database tests need Docker: {exc}")
        pytest.skip("Docker is not running: start Docker Desktop to run the database tests")


@contextlib.contextmanager
def database_containers() -> Iterator[Database]:
    """Postgres and Toxiproxy on one Docker network; the tables migrated."""
    require_docker()
    with Network() as network:
        postgres = (
            PostgresContainer(
                POSTGRES_IMAGE,
                username="orders",
                password="orders-test",
                dbname="orders",
                driver="psycopg",
            )
            .with_network(network)
            .with_network_aliases(PROXY)
        )
        toxiproxy = (
            DockerContainer(TOXIPROXY_IMAGE)
            .with_network(network)
            .with_exposed_ports(API_PORT, PROXY_PORT)
            .waiting_for(HttpWaitStrategy(API_PORT, "/version"))
        )
        with postgres, toxiproxy:
            host = toxiproxy.get_container_host_ip()
            host = "127.0.0.1" if host == "localhost" else host  # Windows: skip the IPv6 try
            api = f"http://{host}:{toxiproxy.get_exposed_port(API_PORT)}"
            proxy = {"name": PROXY, "listen": f"0.0.0.0:{PROXY_PORT}", "upstream": f"{PROXY}:5432"}
            httpx.post(f"{api}/proxies", json=proxy).raise_for_status()
            port = toxiproxy.get_exposed_port(PROXY_PORT)
            url = f"postgresql+psycopg://orders:orders-test@{host}:{port}/orders"
            migrate(url)
            yield Database(url=url, toxiproxy=Toxiproxy(api))


# ---------------------------------------------------------------- payments
Answer = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


def payments_ok(request: httpx.Request) -> httpx.Response:
    """shop-payments when all is well: authorized, then captured."""
    if request.url.path.endswith("/authorize"):
        return httpx.Response(201, json={"payment_id": "pay-1", "status": "authorized"})
    return httpx.Response(200, json={"payment_id": "pay-1", "status": "captured"})


@dataclass
class FakePayments:
    """Stands in for shop-payments: `answer` decides each reply; `received` records calls."""

    answer: Answer = payments_ok
    received: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    headers: list[httpx.Headers] = field(default_factory=list)

    def transport(self) -> httpx.MockTransport:
        async def handle(request: httpx.Request) -> httpx.Response:
            self.received.append((request.url.path, json.loads(request.content or b"{}")))
            self.headers.append(request.headers)
            reply = self.answer(request)
            return await reply if inspect.isawaitable(reply) else reply

        return httpx.MockTransport(handle)

    @property
    def paths(self) -> list[str]:
        return [path for path, _ in self.received]


# ---------------------------------------------------------------- the app
@dataclass(frozen=True)
class Shop:
    http: httpx.Client  # requests over real HTTP to the running service
    lines: LogLines
    payments: FakePayments


def capture_logs() -> LogLines:
    stream = io.StringIO()
    configure_logging(SERVICE, "debug", stream)
    return lambda: [json.loads(line) for line in stream.getvalue().splitlines()]


def log_line(lines: LogLines, timeout_s: float = 2, **match: Any) -> dict[str, Any]:
    """The first log line whose fields equal `match`. Waits a moment for it: the
    "request completed" line is written just after the answer is sent."""
    deadline = time.monotonic() + timeout_s
    while True:
        for line in lines():
            if all(line.get(key) == value for key, value in match.items()):
                return line
        if time.monotonic() > deadline:
            seen = [line["msg"] for line in lines()]
            raise AssertionError(f"no log line with {match}; messages: {seen}")
        time.sleep(0.01)


@contextlib.contextmanager
def running_shop(
    database: Database | None,
    answer: Answer = payments_ok,
    tracer_provider: TracerProvider | None = None,
    faults: Faults | None = None,
    **settings: Any,
) -> Iterator[Shop]:
    """shop-orders on a free port, served by uvicorn as in production, with a fake
    shop-payments; it stops when the block ends. Without a database, any request that
    reaches one fails."""
    lines = capture_logs()
    config = Settings(
        host="127.0.0.1",
        port=0,
        database_url=database.url if database else NO_DATABASE_URL,
        payments_url=PAYMENTS_URL,
        **settings,
    )
    payments = FakePayments(answer)
    app = create_app(
        config,
        payments_transport=payments.transport(),
        tracer_provider=tracer_provider,
        faults=faults,
    )
    listener = bind(config.host, config.port)  # as `shop-orders serve` does
    port = listener.getsockname()[1]
    server = build_server(config, app)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("shop-orders did not start; see the log lines above")
        time.sleep(0.01)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10) as http:
            yield Shop(http=http, lines=lines, payments=payments)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        configure_logging(SERVICE, "info")


def an_order(**changes: Any) -> dict[str, Any]:
    """What the storefront's checkout sends: two socks and a headlamp, 69.93 EUR."""
    order: dict[str, Any] = {
        "cart_id": "cart-1",
        "items": [
            {"product_id": "sku-1002", "quantity": 2, "unit_price_cents": 1499},
            {"product_id": "sku-1005", "quantity": 1, "unit_price_cents": 3995},
        ],
        "total_cents": 6993,
        "currency": "EUR",
    }
    return order | changes
