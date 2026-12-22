"""/api/chaos against the real chaos-controller: its app served by uvicorn, as chaos-controller's
own tests serve it, on platform-db, with targets whose network is a recorder. The fake
controller of the other tests answers as the API expects; this checks that the real one
does too."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from api_testing import ADMIN, ADMIN_PASSWORD, Clock, FakeFeed, FakeMlflow, problem
from chaos_testing import TOKEN, Recorder, running_controller
from chaos_testing import Controller as Running
from chaos_testing import Database as ChaosDatabase
from ingestor_testing import Database
from platform_api.app import create_app
from platform_api.config import Settings
from platform_api.controller import Controller, ControllerError
from platform_api.registry import Registry
from platform_api.users import seed_admin

NAMES = ["db_outage", "db_latency", "payments_crash", "error_spike", "memory_leak", "slow_payments"]


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def chaos(platform_db: Database, recorder: Recorder) -> Iterator[Running]:
    """chaos-controller, running with FAULT_TOKEN = chaos_testing's TOKEN; its faults are
    deleted once it has stopped (and healed what it left)."""
    with running_controller(ChaosDatabase(platform_db.url), recorder.targets()) as running:
        yield running
    platform_db.execute("TRUNCATE chaos.faults, chaos.campaigns RESTART IDENTITY CASCADE")


@pytest.fixture
def client(
    settings: Settings,
    engine: Engine,
    mlflow: FakeMlflow,
    feed: FakeFeed,
    clock: Clock,
    chaos: Running,
) -> Iterator[TestClient]:
    """The app, as conftest's, but calling the real controller."""
    seed_admin(engine, ADMIN, ADMIN_PASSWORD)
    registry = Registry("http://mlflow.test", transport=mlflow.transport())
    faults_by = Controller(chaos.url, SecretStr(TOKEN))
    app = create_app(
        settings, engine, clock=clock, registry=registry, controller=faults_by, feed=feed
    )
    with TestClient(app, base_url="https://testserver") as client:
        yield client
    registry.close()
    faults_by.close()


def _as_admin(client: TestClient) -> dict[str, str]:
    answer = client.post("/api/auth/login", json={"username": ADMIN, "password": ADMIN_PASSWORD})
    return {"Authorization": f"Bearer {answer.json()['access_token']}"}


def _start(client: TestClient, headers: dict[str, str] | None = None, **body: Any) -> Any:
    return client.post("/api/chaos/faults", json=body, headers=headers)


def test_the_scenarios_are_the_controllers(viewer: TestClient) -> None:
    answer = viewer.get("/api/chaos/scenarios")

    assert answer.status_code == 200
    items = answer.json()["items"]
    assert [item["name"] for item in items] == NAMES
    assert items[0] == {
        "name": "db_outage",
        "target": "orders-db",
        "description": "shop-orders loses its database (Toxiproxy)",
        "duration_s": 60,
        "params": {},
    }


def test_a_fault_started_through_the_api_runs_there_and_reads_back(
    client: TestClient, chaos: Running, recorder: Recorder
) -> None:
    admin = _as_admin(client)
    started = _start(client, admin, scenario="error_spike", duration_s=90)

    assert started.status_code == 201, started.text
    fault = started.json()
    assert (fault["scenario"], fault["target"], fault["duration_s"]) == (
        "error_spike",
        "shop-orders",
        90,
    )
    assert (fault["status"], fault["started_by"]) == ("running", "admin")
    assert fault["started_at"].endswith("Z")  # the controller's +00:00, in the API's UTC
    assert "shop-orders" in {target for target, _, _ in recorder.made()}  # it is in place

    listed = client.get("/api/chaos/faults", headers=admin).json()["items"]
    assert listed == [fault]  # read from chaos.faults: the same as the controller answered

    busy = _start(client, admin, scenario="db_outage")
    assert busy.status_code == 409
    assert busy.json()["detail"].startswith(f"fault {fault['id']} (error_spike) runs until ")

    stopped = client.post(f"/api/chaos/faults/{fault['id']}/stop", headers=admin)
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["status"] == "stopped"

    again = client.post(f"/api/chaos/faults/{fault['id']}/stop", headers=admin)
    assert (again.status_code, again.json()) == (
        409,
        problem(409, f"fault {fault['id']} is not running"),
    )
    assert client.post("/api/chaos/faults/42/stop", headers=admin).status_code == 404


def test_the_demo_starts_a_scenario_at_its_own_length(viewer: TestClient) -> None:
    started = _start(viewer, scenario="db_outage")

    assert started.status_code == 201, started.text
    assert (started.json()["duration_s"], started.json()["started_by"]) == (60, "viewer")


def test_an_unknown_scenario_is_the_controllers_422(client: TestClient) -> None:
    answer = _start(client, _as_admin(client), scenario="disk_full")

    assert answer.status_code == 422
    assert answer.json()["detail"].startswith("'disk_full'; known: db_outage, ")


def test_a_target_that_fails_is_a_502(client: TestClient, recorder: Recorder) -> None:
    recorder.failing.add("shop-payments")
    answer = _start(client, _as_admin(client), scenario="slow_payments")

    assert answer.status_code == 502
    assert "shop-payments" in answer.json()["detail"]


def test_a_token_the_controller_does_not_know_is_a_503(chaos: Running) -> None:
    controller = Controller(chaos.url, SecretStr("not-the-fault-token-0123456789"))
    with pytest.raises(ControllerError) as refused:
        controller.scenarios()
    controller.close()

    assert (refused.value.status, refused.value.message) == (
        503,
        "chaos controller refused the API's token",
    )
