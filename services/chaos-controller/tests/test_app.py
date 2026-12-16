"""The HTTP API, served by uvicorn as in production, with recorded targets and a real
Postgres."""

import httpx
import pytest

from chaos_testing import Database, Recorder, running_controller, wait_until


def test_the_health_check_and_metrics_need_no_token(database: Database, recorder: Recorder) -> None:
    with running_controller(database, recorder.targets()) as controller:
        assert httpx.get(f"{controller.url}/healthz").json() == {"status": "ok"}
        metrics = httpx.get(f"{controller.url}/metrics").text
        assert "chaos_faults_total" in metrics
        assert "chaos_campaign_active" in metrics


@pytest.mark.parametrize("header", [None, "Bearer wrong-token-0123456789", "Basic abc"])
def test_everything_else_needs_the_fault_token(
    database: Database, recorder: Recorder, header: str | None
) -> None:
    headers = {} if header is None else {"Authorization": header}
    with running_controller(database, recorder.targets()) as controller:
        response = httpx.post(
            f"{controller.url}/faults", json={"scenario": "db_outage"}, headers=headers
        )

    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"
    assert response.headers["www-authenticate"] == 'Bearer realm="chaos"'
    assert database.scalar("SELECT count(*) FROM chaos.faults") == 0  # nothing started


def test_the_scenarios_are_listed(database: Database, recorder: Recorder) -> None:
    with running_controller(database, recorder.targets()) as controller:
        scenarios = controller.http.get("/scenarios").json()

    assert [scenario["name"] for scenario in scenarios] == [
        "db_outage",
        "db_latency",
        "payments_crash",
        "error_spike",
        "memory_leak",
        "slow_payments",
    ]
    assert scenarios[0] == {
        "name": "db_outage",
        "target": "orders-db",
        "description": "shop-orders loses its database (Toxiproxy)",
        "duration_s": 60,
        "params": {},
    }


def test_a_fault_from_start_to_stop(database: Database, recorder: Recorder) -> None:
    with running_controller(database, recorder.targets()) as controller:
        started = controller.http.post(
            "/faults", json={"scenario": "error_spike", "duration_s": 90}
        )
        fault = started.json()
        busy = controller.http.post("/faults", json={"scenario": "db_outage"})
        stopped = controller.http.post(f"/faults/{fault['id']}/stop")
        again = controller.http.post(f"/faults/{fault['id']}/stop")
        listed = controller.http.get("/faults", params={"limit": 5}).json()
        lines = controller.lines()

    assert started.status_code == 201
    assert fault["status"] == "running"
    assert (fault["scenario"], fault["target"], fault["duration_s"]) == (
        "error_spike",
        "shop-orders",
        90,
    )
    assert fault["params"] == {"error_rate": 0.3}
    assert fault["started_at"].endswith("+00:00")
    assert busy.status_code == 409
    assert busy.json()["error"] == "busy"
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "stopped"
    assert again.status_code == 409
    assert again.json()["error"] == "not_running"
    assert [row["id"] for row in listed] == [fault["id"]]
    messages = [line["msg"] for line in lines]
    assert "fault started" in messages
    assert "fault ended" in messages


def test_a_fault_ends_by_itself(database: Database, recorder: Recorder) -> None:
    with running_controller(database, recorder.targets()) as controller:
        fault = controller.http.post(
            "/faults", json={"scenario": "db_outage", "duration_s": 1}
        ).json()
        wait_until(
            lambda: controller.http.get(f"/faults/{fault['id']}").json()["status"] == "ended"
        )


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"scenario": "disk_full"}, "unknown_scenario"),
        ({"scenario": "db_outage", "duration_s": 0}, "invalid_request"),
        ({"scenario": "db_outage", "duration_s": 3601}, "invalid_request"),
        ({"scenario": "db_outage", "duration_s": "60"}, "invalid_request"),  # text, not a number
        ({"scenario": "db_outage", "duraton_s": 60}, "invalid_request"),  # misspelt
        ({}, "invalid_request"),
    ],
)
def test_a_wrong_request_is_refused(
    database: Database, recorder: Recorder, body: dict[str, object], code: str
) -> None:
    with running_controller(database, recorder.targets()) as controller:
        response = controller.http.post("/faults", json=body)

    assert response.status_code == 400
    assert response.json()["error"] == code
    assert database.scalar("SELECT count(*) FROM chaos.faults") == 0


def test_a_target_that_fails_is_a_502(database: Database, recorder: Recorder) -> None:
    recorder.failing.add("shop-payments")
    with running_controller(database, recorder.targets()) as controller:
        response = controller.http.post("/faults", json={"scenario": "slow_payments"})

    assert response.status_code == 502
    assert response.json()["error"] == "target_failed"
    assert database.scalar("SELECT status FROM chaos.faults") == "failed"


def test_an_unknown_fault_is_a_404(database: Database, recorder: Recorder) -> None:
    with running_controller(database, recorder.targets()) as controller:
        assert controller.http.get("/faults/42").json()["error"] == "not_found"
        assert controller.http.post("/faults/42/stop").status_code == 404


def test_at_start_it_heals_what_a_dead_controller_left(
    database: Database, recorder: Recorder
) -> None:
    database.execute(
        "INSERT INTO chaos.faults (scenario, target, params, duration_s, status)"
        " VALUES ('db_outage', 'orders-db', '{}', 60, 'running')"
    )

    with running_controller(database, recorder.targets()):
        pass

    assert database.scalar("SELECT status FROM chaos.faults") == "aborted"
    assert ("toxiproxy", "POST", "/proxies/orders-db") in recorder.made()


def test_stopping_the_controller_heals_the_running_fault(
    database: Database, recorder: Recorder
) -> None:
    with running_controller(database, recorder.targets()) as controller:
        controller.http.post("/faults", json={"scenario": "error_spike", "duration_s": 600})
        recorder.made()

    assert database.scalar("SELECT status FROM chaos.faults") == "stopped"
    assert recorder.made() == [("shop-orders", "DELETE", "/admin/faults")]


# ---------------------------------------------------------------- campaigns

CAMPAIGN = {
    "count": 2,
    "gap_min_s": 1,
    "gap_max_s": 1,
    "duration_s": 1,
    "scenarios": ["db_outage", "error_spike"],
    "seed": 7,
}
LONG_GAPS = {**CAMPAIGN, "gap_min_s": 600, "gap_max_s": 600}


def test_a_campaign_from_start_to_end(database: Database, recorder: Recorder) -> None:
    with running_controller(database, recorder.targets()) as controller:
        response = controller.http.post("/campaigns", json=CAMPAIGN)
        assert response.status_code == 201
        campaign = response.json()
        busy = controller.http.post("/faults", json={"scenario": "db_outage"})
        assert (busy.status_code, busy.json()["error"]) == (409, "busy")
        assert controller.http.post("/campaigns", json=CAMPAIGN).status_code == 409
        wait_until(
            lambda: controller.http.get(f"/campaigns/{campaign['id']}").json()["status"] == "ended",
            timeout_s=20,
        )
        ended = controller.http.get(f"/campaigns/{campaign['id']}").json()
        listed = controller.http.get("/campaigns").json()
        messages = [line["msg"] for line in controller.lines()]

    assert (campaign["status"], campaign["seed"], campaign["ended_at"]) == ("running", 7, None)
    planned = [step["scenario"] for step in campaign["plan"]["steps"]]
    assert sorted(planned) == ["db_outage", "error_spike"]  # one round: each once
    assert [fault["scenario"] for fault in ended["faults"]] == planned
    assert {(fault["campaign_id"], fault["status"]) for fault in ended["faults"]} == {
        (campaign["id"], "ended")
    }
    assert [listed_campaign["id"] for listed_campaign in listed] == [campaign["id"]]
    assert {"campaign started", "campaign ended"} <= set(messages)


def test_a_campaign_can_be_stopped(database: Database, recorder: Recorder) -> None:
    with running_controller(database, recorder.targets()) as controller:
        campaign = controller.http.post("/campaigns", json=LONG_GAPS).json()
        stopped = controller.http.post(f"/campaigns/{campaign['id']}/stop")
        again = controller.http.post(f"/campaigns/{campaign['id']}/stop")
        missing = controller.http.get("/campaigns/42")
        missing_stop = controller.http.post("/campaigns/42/stop")

    assert (stopped.status_code, stopped.json()["status"]) == (200, "stopped")
    assert (again.status_code, again.json()["error"]) == (409, "not_running")
    assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
    assert missing_stop.status_code == 404


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"gap_min_s": 600, "gap_max_s": 300}, "invalid_request"),
        ({"gap_min_s": 0}, "invalid_request"),
        ({"count": 0}, "invalid_request"),
        ({"count": 101}, "invalid_request"),
        ({"count": "6"}, "invalid_request"),  # text, not a number
        ({"scenarios": []}, "invalid_request"),
        ({"scenarios": ["db_outage", "disk_full"]}, "unknown_scenario"),
        ({"seed": -1}, "invalid_request"),
        ({"seed": 2**53}, "invalid_request"),  # beyond what JSON keeps exact
        ({"cuont": 6}, "invalid_request"),  # misspelt
    ],
)
def test_a_wrong_campaign_is_refused(
    database: Database, recorder: Recorder, body: dict[str, object], code: str
) -> None:
    with running_controller(database, recorder.targets()) as controller:
        response = controller.http.post("/campaigns", json=body)

    assert response.status_code == 400
    assert response.json()["error"] == code
    assert database.scalar("SELECT count(*) FROM chaos.campaigns") == 0


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/campaigns"),
        ("GET", "/campaigns"),
        ("GET", "/campaigns/1"),
        ("POST", "/campaigns/1/stop"),
    ],
)
def test_the_campaign_routes_need_the_fault_token(
    database: Database, recorder: Recorder, method: str, path: str
) -> None:
    with running_controller(database, recorder.targets()) as controller:
        response = httpx.request(method, f"{controller.url}{path}", json=CAMPAIGN)

    assert response.status_code == 401
    assert database.scalar("SELECT count(*) FROM chaos.campaigns") == 0


def test_stopping_the_controller_stops_the_campaign(database: Database, recorder: Recorder) -> None:
    with running_controller(database, recorder.targets()) as controller:
        controller.http.post("/campaigns", json=LONG_GAPS)

    assert database.scalar("SELECT status FROM chaos.campaigns") == "stopped"


def test_at_start_it_aborts_the_campaign_a_dead_controller_left(
    database: Database, recorder: Recorder
) -> None:
    database.execute(
        "INSERT INTO chaos.campaigns"
        " (seed, scenarios, gap_min_s, gap_max_s, plan, started_at, planned_end, status)"
        " VALUES (1, '[]', 1, 1, '{}', now(), now(), 'running')"
    )

    with running_controller(database, recorder.targets()):
        pass

    assert database.scalar("SELECT status FROM chaos.campaigns") == "aborted"
