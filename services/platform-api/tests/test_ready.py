"""/readyz (ADR 0059): ready when platform-db answers and the API's migrations are all
applied; the other services' missing tables listed but not required; the live feed's
state shown."""

import socket
import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, make_url

from api_testing import FakeFeed, as_role, problem
from ingestor_testing import Database
from platform_api import ready, sources, store
from platform_api.app import create_app
from platform_api.config import Settings


def test_ready_answers_without_a_token(client: TestClient) -> None:
    answer = client.get("/readyz")

    assert answer.status_code == 200
    assert answer.json() == {
        "status": "ready",
        "migrations": ready.head(),
        "missing_tables": [],  # conftest runs every service's migrations
        "live_feed": "reading",
    }


@pytest.fixture
def behind(database: Database) -> Iterator[str]:
    """The API's migrations one behind the code's, as before `migrate` runs."""
    head = ready.head()
    database.execute("UPDATE api.alembic_version SET version_num = '0003'")
    yield head
    database.scalar(
        "UPDATE api.alembic_version SET version_num = :head RETURNING version_num", head=head
    )


def test_not_ready_until_the_apis_migrations_are_applied(client: TestClient, behind: str) -> None:
    answer = client.get("/readyz")

    assert (answer.status_code, answer.json()) == (
        503,
        problem(503, f"not ready: the API's migrations are at 0003, not {behind}: run migrate"),
    )


@pytest.fixture
def without_faults(database: Database) -> Iterator[None]:
    """chaos-controller's table gone, as before its own migrations run."""
    database.execute("ALTER TABLE chaos.faults RENAME TO faults_not_yet")
    yield
    database.execute("ALTER TABLE chaos.faults_not_yet RENAME TO faults")


def test_another_services_missing_table_is_listed_but_it_stays_ready(
    client: TestClient, without_faults: None
) -> None:
    answer = client.get("/readyz")

    assert answer.status_code == 200
    assert answer.json()["missing_tables"] == ["chaos.faults"]


def a_closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_not_ready_without_platform_db(settings: Settings, database: Database) -> None:
    nowhere = make_url(as_role(database.url)).set(host="127.0.0.1", port=a_closed_port())
    engine = create_engine(nowhere, connect_args={"connect_timeout": 2})
    with TestClient(
        create_app(settings, engine, feed=FakeFeed()), base_url="https://testserver"
    ) as client:
        started = time.monotonic()
        answer = client.get("/readyz")

    assert (answer.status_code, answer.json()) == (
        503,
        problem(503, "not ready: platform-db not reachable"),
    )
    assert time.monotonic() - started < 10
    engine.dispose()


def test_the_live_feed_waiting_is_shown(settings: Settings, engine: Engine) -> None:
    client = TestClient(
        create_app(settings, engine, feed=FakeFeed()), base_url="https://testserver"
    )
    # No `with`: the app's lifespan never runs, so the feed never starts.

    answer = client.get("/readyz")

    assert (answer.status_code, answer.json()["live_feed"]) == (200, "waiting")


def test_every_table_the_api_reads_is_checked() -> None:
    expected = {
        f"{table.schema or 'public'}.{table.name}"
        for metadata in (
            store.metadata,
            sources.log_ingestor,
            sources.detector,
            sources.correlator,
            sources.chaos_controller,
        )
        for table in metadata.tables.values()
    }

    assert set(ready.tables()) == expected
    assert {"api.users", "public.log_events", "detector.window_scores", "chaos.faults"} <= expected
