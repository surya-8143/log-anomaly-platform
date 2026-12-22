"""/chaos: the scenarios and faults for anyone signed in; starting faults for the admin at
will and for the demo viewers at most once in 10 minutes together; stopping for admins."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_testing import (
    ADMIN,
    ADMIN_PASSWORD,
    SCENARIOS,
    Clock,
    FakeController,
    Rows,
    at,
    fault_row,
    iso,
)
from chaos_controller import store as chaos
from ingestor_testing import Database
from platform_api.config import SERVICE
from py_common.logs import configure_logging

MINUTE = timedelta(minutes=1)


def _as_admin(client: TestClient) -> dict[str, str]:
    answer = client.post("/auth/login", json={"username": ADMIN, "password": ADMIN_PASSWORD})
    return {"Authorization": f"Bearer {answer.json()['access_token']}"}


def _start(client: TestClient, headers: dict[str, str] | None = None, **body: Any) -> Any:
    return client.post("/chaos/faults", json={"scenario": "db_outage", **body}, headers=headers)


def test_anyone_signed_in_sees_the_scenarios(viewer: TestClient, rows: Rows) -> None:
    answer = viewer.get("/chaos/scenarios")
    assert answer.status_code == 200
    assert answer.json() == {"items": SCENARIOS, "next_start_at": None, "demo_every_s": 600}


def test_the_admin_starts_any_scenario_for_any_length_again_and_again(
    client: TestClient, rows: Rows, controller: FakeController, platform_db: Database
) -> None:
    admin = _as_admin(client)
    first = _start(client, admin, scenario="slow_payments", duration_s=600)
    second = _start(client, admin)

    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json()["duration_s"] == 600
    assert first.json()["started_by"] == "admin"
    assert first.json()["started_at"] == "2026-12-21T10:00:00.250000Z"  # in UTC, as every time
    assert controller.started == [
        {"scenario": "slow_payments", "duration_s": 600},
        {"scenario": "db_outage"},
    ]
    recorded = platform_db.rows(
        "SELECT role, scenario, duration_s, fault_id FROM api.chaos_starts ORDER BY start_id"
    )
    assert recorded == [
        {"role": "admin", "scenario": "slow_payments", "duration_s": 600, "fault_id": 1},
        {"role": "admin", "scenario": "db_outage", "duration_s": None, "fault_id": 2},
    ]


def test_the_demo_starts_one_fault_in_10_minutes_for_every_viewer_together(
    viewer: TestClient, rows: Rows, controller: FakeController, clock: Clock
) -> None:
    assert _start(viewer).status_code == 201

    clock.advance(4 * MINUTE)
    again = _start(viewer)  # the same viewer, or any other: one bucket
    assert again.status_code == 429
    assert again.headers["retry-after"] == "360"
    assert again.json() == {
        "detail": "the demo starts one fault every 10 minutes: try again in 360 s"
    }
    scenarios = viewer.get("/chaos/scenarios").json()
    assert scenarios["next_start_at"] is not None

    clock.advance(5 * MINUTE)  # 9 minutes on: still too soon
    late = _start(viewer)
    assert (late.status_code, late.headers["retry-after"]) == (429, "60")

    clock.advance(MINUTE)
    assert _start(viewer).status_code == 201
    assert len(controller.started) == 2


def test_the_admin_is_not_held_back_by_the_demo(
    viewer: TestClient, rows: Rows, controller: FakeController
) -> None:
    assert _start(viewer).status_code == 201
    assert _start(viewer, _as_admin(viewer)).status_code == 201
    assert len(controller.started) == 2


def test_an_admins_start_does_not_use_up_the_demos_turn(
    viewer: TestClient, rows: Rows, controller: FakeController
) -> None:
    assert _start(viewer, _as_admin(viewer)).status_code == 201
    assert _start(viewer).status_code == 201


def test_the_demo_starts_a_scenario_at_its_own_length_only(
    viewer: TestClient, rows: Rows, controller: FakeController
) -> None:
    answer = _start(viewer, duration_s=3_600)
    assert (answer.status_code, answer.json()) == (
        403,
        {"detail": "viewers start a scenario at its own length"},
    )
    assert controller.started == []


@pytest.mark.parametrize(
    ("refuse", "status"),
    [((409, "busy"), 409), ((400, "unknown_scenario"), 422), ((502, "target_failed"), 502)],
)
def test_a_start_the_controller_refuses_records_nothing_and_costs_the_demo_nothing(
    viewer: TestClient,
    rows: Rows,
    controller: FakeController,
    platform_db: Database,
    refuse: tuple[int, str],
    status: int,
) -> None:
    controller.refuse = refuse
    assert _start(viewer).status_code == status
    assert platform_db.scalar("SELECT count(*) FROM api.chaos_starts") == 0

    controller.refuse = None
    assert _start(viewer).status_code == 201  # the 10 minutes start only now


def test_two_demo_clicks_at_once_start_one_fault(
    viewer: TestClient, rows: Rows, controller: FakeController
) -> None:
    controller.slow_s = 0.5  # long enough for the second click to arrive meanwhile
    headers = dict(viewer.headers)
    with ThreadPoolExecutor(2) as pool:
        answers = list(
            pool.map(
                lambda _: viewer.post(
                    "/chaos/faults", json={"scenario": "db_outage"}, headers=headers
                ),
                range(2),
            )
        )
    assert sorted(answer.status_code for answer in answers) == [201, 429]
    assert len(controller.started) == 1


def test_without_the_controller_starting_is_a_503_and_the_log_says_why(
    viewer: TestClient, rows: Rows, controller: FakeController, capsys: pytest.CaptureFixture[str]
) -> None:
    controller.down = True
    configure_logging(SERVICE)
    capsys.readouterr()

    answer = _start(viewer)

    assert (answer.status_code, answer.json()) == (
        503,
        {"detail": "chaos controller not reachable"},
    )
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines() if "{" in line]
    warning = next(line for line in logged if line["msg"] == "chaos controller unavailable")
    assert "connection refused" in warning["reason"]


def test_faults_come_newest_first_with_who_started_them(
    viewer: TestClient, rows: Rows, controller: FakeController
) -> None:
    rows.add(
        chaos.faults,
        fault_row(1, at(0)),
        fault_row(2, at(10), "slow_payments"),
        fault_row(3, at(20)),
    )
    controller.next_id = 3
    assert _start(viewer).status_code == 201  # the API started fault 3

    first = viewer.get("/chaos/faults", params={"limit": 2}).json()
    last = viewer.get("/chaos/faults", params={"limit": 2, "cursor": first["next"]}).json()

    assert [(item["id"], item["started_by"]) for item in first["items"]] == [
        (3, "viewer"),
        (2, None),
    ]
    assert ([item["id"] for item in last["items"]], last["next"]) == ([1], None)
    assert last["items"][0]["started_at"] == iso(at(0) + timedelta(seconds=0.25))
    assert last["items"][0]["ended_at"] == iso(at(0) + timedelta(seconds=60.3))


def test_a_faults_times_are_to_the_millisecond_as_the_controller_gives_them(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(chaos.faults, fault_row(1, at(0), started_at=at(0) + timedelta(microseconds=935782)))

    [fault] = viewer.get("/chaos/faults").json()["items"]

    assert fault["started_at"] == "2026-12-21T10:00:00.935000Z"  # cut, as isoformat cuts


@pytest.mark.parametrize(
    ("params", "ids"), [({"scenario": "slow_payments"}, [2]), ({"status": "failed"}, [3])]
)
def test_faults_filtered(
    viewer: TestClient, rows: Rows, params: dict[str, str], ids: list[int]
) -> None:
    rows.add(
        chaos.faults,
        fault_row(1, at(0)),
        fault_row(2, at(10), "slow_payments"),
        fault_row(3, at(20), status="failed", error="Toxiproxy: refused"),
    )
    assert [
        item["id"] for item in viewer.get("/chaos/faults", params=params).json()["items"]
    ] == ids


def test_only_an_admin_stops_a_fault(
    viewer: TestClient, rows: Rows, controller: FakeController
) -> None:
    assert viewer.post("/chaos/faults/1/stop").status_code == 403
    stopped = viewer.post("/chaos/faults/1/stop", headers=_as_admin(viewer))
    assert (stopped.status_code, stopped.json()["status"]) == (200, "stopped")
    assert controller.stopped == [1]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/chaos/scenarios"),
        ("GET", "/chaos/faults"),
        ("POST", "/chaos/faults"),
        ("POST", "/chaos/faults/1/stop"),
    ],
)
def test_chaos_needs_a_sign_in(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path, json={"scenario": "db_outage"}).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"scenario": ""},
        {"scenario": "x" * 33},
        {"scenario": "db_outage", "duration_s": 0},
        {"scenario": "db_outage", "duration_s": 3_601},
        {"scenario": "db_outage", "extra": 1},
    ],
)
def test_a_bad_start_is_refused_before_the_controller_is_asked(
    client: TestClient, rows: Rows, controller: FakeController, body: dict[str, Any]
) -> None:
    assert client.post("/chaos/faults", json=body, headers=_as_admin(client)).status_code == 422
    assert controller.started == []
