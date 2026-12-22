"""Fixtures for platform-api's tests: platform-db's Postgres with every other service's
tables, and the API's role and schema made by `platform-api migrate`."""

from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine

from api_testing import (
    ADMIN,
    ADMIN_PASSWORD,
    FAULT_TOKEN,
    JWT_SECRET,
    ROLE,
    Clock,
    FakeController,
    FakeFeed,
    FakeMlflow,
    Logged,
    Rows,
    Ticks,
    as_role,
)
from chaos_controller.cli import migrate as migrate_chaos
from correlator.cli import migrate as migrate_correlator
from detector.cli import migrate as migrate_detector
from ingestor_testing import Database, Kafka, Redpanda, database_container
from platform_api.app import create_app
from platform_api.auth import admin_only
from platform_api.cli import migrate
from platform_api.config import Settings
from platform_api.controller import Controller
from platform_api.registry import Registry
from platform_api.users import User, seed_admin


@pytest.fixture(scope="session")
def platform_db(docker: None) -> Iterator[Database]:
    """Postgres with log-ingestor's, the detector's, the correlator's and chaos-controller's
    tables, as platform-db's owner, started once for the whole test run."""
    with database_container() as database:
        migrate_detector(database.url)
        migrate_correlator(database.url)
        migrate_chaos(database.url)
        yield database


@pytest.fixture
def database(platform_db: Database) -> Iterator[Database]:
    """platform-db as its owner, with no API role or schema; both removed after the test."""
    yield platform_db
    platform_db.execute("DROP SCHEMA IF EXISTS api CASCADE")
    platform_db.execute(f"DROP ROLE IF EXISTS {ROLE}")


@pytest.fixture
def api(database: Database) -> Database:
    """Migrated: platform-db as the API's role sees it."""
    migrate(database.url, as_role(database.url))
    return Database(as_role(database.url))


@pytest.fixture
def engine(api: Database) -> Iterator[Engine]:
    """A pool to the migrated database, as the API's role."""
    engine = create_engine(api.url)
    yield engine
    engine.dispose()


@pytest.fixture
def settings(database: Database) -> Settings:
    """The app's settings, with rate limits no other test reaches (test_limits.py lowers
    them)."""
    return Settings(
        database_url=as_role(database.url),
        admin_database_url=database.url,
        jwt_secret=SecretStr(JWT_SECRET),
        sign_in_per_minute=1_000_000,
        requests_per_minute=1_000_000,
    )


@pytest.fixture
def mlflow() -> FakeMlflow:
    """The fake MLflow the `client` fixture's app asks: empty until a test fills it."""
    return FakeMlflow()


@pytest.fixture
def controller() -> FakeController:
    """The fake chaos-controller the `client` fixture's app calls, with FAULT_TOKEN."""
    return FakeController()


@pytest.fixture
def feed() -> FakeFeed:
    """The fake live feed the `client` fixture's app reads: quiet until a test pushes."""
    return FakeFeed()


@pytest.fixture(scope="session")
def kafka(docker: None) -> Iterator[Kafka]:
    """Redpanda, started once for the whole test run (a few seconds), for the live feed."""
    with Redpanda() as redpanda:
        yield Kafka(redpanda.get_bootstrap_server())


@pytest.fixture
def logged() -> Iterator[Logged]:
    """The log lines the test makes; afterwards the log goes to stdout again."""
    logs = Logged()
    yield logs
    logs.stop()


@pytest.fixture
def ticks() -> Ticks:
    """The `client` fixture's app's clock for rate limits: still, until a test moves it."""
    return Ticks()


@pytest.fixture
def clock() -> Clock:
    """The `client` fixture's app's clock: the wall clock, until a test moves it."""
    return Clock()


@pytest.fixture
def client(
    settings: Settings,
    engine: Engine,
    mlflow: FakeMlflow,
    controller: FakeController,
    feed: FakeFeed,
    clock: Clock,
    ticks: Ticks,
) -> Iterator[TestClient]:
    """The app, with the admin account and a route only admins may call (/probe/admin),
    asking `mlflow` for the models and `controller` for faults, reading `feed` for
    /ws/live, on `clock`.

    HTTPS, so that the client keeps and sends the Secure refresh cookie, as a browser does.
    """
    seed_admin(engine, ADMIN, ADMIN_PASSWORD)
    registry = Registry("http://mlflow.test", transport=mlflow.transport())
    faults_by = Controller(
        "http://chaos.test", SecretStr(FAULT_TOKEN), transport=controller.transport()
    )
    app = create_app(
        settings,
        engine,
        clock=clock,
        registry=registry,
        controller=faults_by,
        feed=feed,
        ticks=ticks,
    )
    probe = APIRouter()

    @probe.get("/probe/admin")
    def admin_probe(user: Annotated[User, Depends(admin_only)]) -> dict[str, str]:
        return {"user": user.username}

    app.include_router(probe)
    with TestClient(app, base_url="https://testserver") as client:
        yield client
    registry.close()
    faults_by.close()


@pytest.fixture
def viewer(client: TestClient) -> TestClient:
    """The client, signed in as the demo viewer: its requests carry the access token."""
    answer = client.post("/auth/demo")
    assert answer.status_code == 200, answer.text
    client.headers["Authorization"] = f"Bearer {answer.json()['access_token']}"
    return client


@pytest.fixture
def rows(platform_db: Database) -> Iterator[Rows]:
    """Writes other services' rows; every one of them is deleted after the test."""
    writer = Rows(platform_db.url)
    yield writer
    writer.close()
    platform_db.reset()
    platform_db.execute(
        "TRUNCATE detector.window_scores, detector.anomalies, detector.model_events,"
        " incidents.incidents, chaos.faults, chaos.campaigns CASCADE"
    )
