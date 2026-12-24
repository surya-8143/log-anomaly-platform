"""Test helpers for chaos-controller: a real Postgres (platform-db's image) with the chaos
schema migrated, a real Toxiproxy, targets whose network is a recorder, and the controller
served by uvicorn in a thread.

Imported by name from the tests (the root pyproject adds this folder to pytest's path).
"""

import contextlib
import io
import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import yaml
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import HttpWaitStrategy

from chaos_controller.app import create_app
from chaos_controller.cli import bind, build_server, migrate
from chaos_controller.config import SERVICE, Settings
from chaos_controller.scenarios import Targets
from chaos_controller.targets import Hooks, TargetError, Toxiproxy
from py_common.logs import configure_logging

ROOT = Path(__file__).resolve().parents[3]
TOKEN = "test-fault-token-0123456789"
SHOP = ("shop-storefront", "shop-orders", "shop-payments")


def compose_image(service: str) -> str:
    """The image Compose runs for a service, so the tests and the stack use the same one."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    return str(compose["services"][service]["image"])


# ---------------------------------------------------------------- the database
@dataclass(frozen=True)
class Database:
    url: str

    def rows(self, sql: str, **params: Any) -> list[dict[str, Any]]:
        engine = create_engine(self.url)
        try:
            with engine.connect() as connection:
                return [dict(row) for row in connection.execute(text(sql), params).mappings()]
        finally:
            engine.dispose()

    def scalar(self, sql: str, **params: Any) -> Any:
        engine = create_engine(self.url)
        try:
            with engine.connect() as connection:
                return connection.execute(text(sql), params).scalar_one_or_none()
        finally:
            engine.dispose()

    def execute(self, sql: str, **params: Any) -> None:
        engine = create_engine(self.url)
        try:
            with engine.begin() as connection:
                connection.execute(text(sql), params)
        finally:
            engine.dispose()

    def reset(self) -> None:
        self.execute("TRUNCATE chaos.faults, chaos.campaigns RESTART IDENTITY")


@contextlib.contextmanager
def database_container() -> Iterator[Database]:
    """Postgres with the chaos schema migrated. Needs Docker (the root conftest's `docker`
    fixture checks it)."""
    postgres = PostgresContainer(
        compose_image("platform-db"),
        username="platform",
        password="platform-test",
        dbname="platform",
        driver="psycopg",
    )
    with postgres:
        host = postgres.get_container_host_ip()
        host = "127.0.0.1" if host == "localhost" else host  # Windows: skip the IPv6 try
        url = f"postgresql+psycopg://platform:platform-test@{host}:{postgres.get_exposed_port(5432)}/platform"
        migrate(url)
        yield Database(url)


# ---------------------------------------------------------------- Toxiproxy
@contextlib.contextmanager
def toxiproxy_container() -> Iterator[str]:
    """Compose's Toxiproxy with an `orders-db` proxy (its upstream is never used); yields
    the API's URL."""
    container = (
        DockerContainer(compose_image("toxiproxy"))
        .with_exposed_ports(8474)
        .waiting_for(HttpWaitStrategy(8474, "/version"))
    )
    with container:
        host = container.get_container_host_ip()
        host = "127.0.0.1" if host == "localhost" else host
        api = f"http://{host}:{container.get_exposed_port(8474)}"
        proxy = {"name": "orders-db", "listen": "0.0.0.0:8666", "upstream": "127.0.0.1:1"}
        httpx.post(f"{api}/proxies", json=proxy).raise_for_status()
        yield api


# ---------------------------------------------------------------- recorded targets
@dataclass(frozen=True)
class Call:
    target: str  # the host: toxiproxy, shop-orders, ... or "docker"
    method: str
    path: str
    body: Any = None
    authorization: str | None = None


@dataclass
class Recorder:
    """The targets' network, faked: every call is recorded and answered 200, unless
    `failing` names its target."""

    calls: list[Call] = field(default_factory=list)
    failing: set[str] = field(default_factory=set)

    def answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        call = Call(
            request.url.host,
            request.method,
            request.url.path,
            body,
            request.headers.get("authorization"),
        )
        self.calls.append(call)
        if call.target in self.failing:
            return httpx.Response(500, text="broken on purpose")
        return httpx.Response(200, json={"name": "orders-db", "enabled": True, "toxics": []})

    def targets(self) -> Targets:
        transport = httpx.MockTransport(self.answer)
        return Targets(
            toxiproxy=Toxiproxy("http://toxiproxy", "orders-db", transport),
            hooks={name: Hooks(name, f"http://{name}", TOKEN, transport) for name in SHOP},
            backend=RecordedBackend(self),
        )

    def made(self) -> list[tuple[str, str, str]]:
        """The calls, without bodies, and forgets them."""
        made = [(call.target, call.method, call.path) for call in self.calls]
        self.calls.clear()
        return made


@dataclass
class RecordedBackend:
    recorder: Recorder

    def crash(self, service: str) -> None:
        self._record("crash", service)

    def ensure_running(self, service: str) -> None:
        self._record("ensure_running", service)

    def close(self) -> None:
        """Nothing to close."""

    def _record(self, action: str, service: str) -> None:
        self.recorder.calls.append(Call("docker", action, service))
        if "docker" in self.recorder.failing:
            raise TargetError(f"{service}: broken on purpose")


# ---------------------------------------------------------------- the controller
@dataclass(frozen=True)
class Controller:
    url: str
    http: httpx.Client  # sends the fault token
    lines: Callable[[], list[dict[str, Any]]]


def settings(database: Database, **changes: Any) -> Settings:
    return Settings(
        fault_token=SecretStr(TOKEN),
        database_url=database.url,
        host="127.0.0.1",
        port=0,
        **changes,
    )


@contextlib.contextmanager
def running_controller(database: Database, targets: Targets) -> Iterator[Controller]:
    """chaos-controller on a free port, served by uvicorn as `serve` does, with the given
    targets; stopped (as by SIGTERM) when the block ends."""
    stream = io.StringIO()
    configure_logging(SERVICE, stream=stream)
    config = settings(database)
    listener = bind(config.host, config.port)
    port = listener.getsockname()[1]
    server = build_server(config, create_app(config, targets))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("chaos-controller did not start; see the log lines above")
        time.sleep(0.01)
    try:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", headers=headers, trust_env=False, timeout=10
        ) as http:
            yield Controller(
                f"http://127.0.0.1:{port}",
                http,
                lambda: [json.loads(line) for line in stream.getvalue().splitlines()],
            )
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        configure_logging(SERVICE)


class SteppedClock:
    """The wall clock, put ahead on request, as Docker Desktop puts its VM's clock right."""

    def __init__(self) -> None:
        self.ahead = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.ahead


def wait_until(condition: Callable[[], bool], timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, f"not within {timeout_s:.0f} s"
        time.sleep(0.02)
