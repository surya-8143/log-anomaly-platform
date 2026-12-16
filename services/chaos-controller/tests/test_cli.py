"""The command line: the client commands people type (against a fake controller), and the
server commands Compose runs."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from chaos_controller.cli import main
from chaos_controller.config import Settings
from chaos_testing import TOKEN, Database

FAULT = {
    "id": 7,
    "scenario": "db_outage",
    "target": "orders-db",
    "params": {},
    "duration_s": 60,
    "requested_at": "2026-12-16T10:00:00.000+00:00",
    "started_at": "2026-12-16T10:00:00.250+00:00",
    "planned_end": "2026-12-16T10:01:00.250+00:00",
    "ended_at": None,
    "status": "running",
    "error": None,
}


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [*Settings.model_fields, "chaos_url"]:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("FAULT_TOKEN", TOKEN)


class FakeController:
    """Answers like the controller; remembers what it was asked."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response]) -> None:
        self.asked: list[tuple[str, str, Any]] = []
        self._answer = answer

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else None
            self.asked.append((request.method, str(request.url.copy_with(scheme="http")), body))
            assert request.headers["authorization"] == f"Bearer {TOKEN}"
            return self._answer(request)

        return httpx.MockTransport(handle)


def test_inject_starts_a_fault_and_says_when_it_ends(capsys: pytest.CaptureFixture[str]) -> None:
    controller = FakeController(lambda _: httpx.Response(201, json=FAULT))

    code = main(["inject", "db_outage", "--duration", "60"], controller.transport())

    assert code == 0
    assert controller.asked == [
        ("POST", "http://127.0.0.1:8120/faults", {"scenario": "db_outage", "duration_s": 60})
    ]
    assert capsys.readouterr().out == (
        "started  fault 7: db_outage on orders-db, 10:00:00 to 10:01:00 UTC\n"
    )


def test_inject_can_wait_for_the_end(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("chaos_controller.cli.time.sleep", lambda _: None)
    ended = {**FAULT, "status": "ended", "ended_at": "2026-12-16T10:01:00.300+00:00"}
    answers = iter([httpx.Response(201, json=FAULT), httpx.Response(200, json=FAULT)])
    controller = FakeController(lambda _: next(answers, httpx.Response(200, json=ended)))

    assert main(["inject", "db_outage", "--wait"], controller.transport()) == 0

    assert capsys.readouterr().out.splitlines()[-1] == (
        "ended    fault 7: db_outage on orders-db, 10:00:00 to 10:01:00 UTC"
    )


def test_a_refusal_is_shown_with_its_reason(capsys: pytest.CaptureFixture[str]) -> None:
    busy = {"error": "busy", "message": "fault 6 (slow_payments) runs until 10:02:00 UTC"}
    controller = FakeController(lambda _: httpx.Response(409, json=busy))

    assert main(["inject", "db_outage"], controller.transport()) == 1

    assert capsys.readouterr().err == (
        "POST /faults: 409 busy: fault 6 (slow_payments) runs until 10:02:00 UTC\n"
    )


def test_a_controller_that_is_not_running_is_explained(capsys: pytest.CaptureFixture[str]) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert main(["faults"], FakeController(down).transport()) == 1

    assert "task up PROFILES=shop,pipeline,chaos" in capsys.readouterr().err


def test_stop_heals_the_running_fault(capsys: pytest.CaptureFixture[str]) -> None:
    stopped = {**FAULT, "status": "stopped", "ended_at": "2026-12-16T10:00:20.000+00:00"}

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[FAULT] if request.method == "GET" else stopped)

    controller = FakeController(answer)

    assert main(["stop"], controller.transport()) == 0

    assert [asked[:2] for asked in controller.asked] == [
        ("GET", "http://127.0.0.1:8120/faults?limit=1"),
        ("POST", "http://127.0.0.1:8120/faults/7/stop"),
    ]
    assert capsys.readouterr().out == (
        "stopped  fault 7: db_outage on orders-db, 10:00:00 to 10:00:20 UTC\n"
    )


def test_stop_with_nothing_running(capsys: pytest.CaptureFixture[str]) -> None:
    ended = {**FAULT, "status": "ended"}
    controller = FakeController(lambda _: httpx.Response(200, json=[ended]))

    assert main(["stop"], controller.transport()) == 0

    assert capsys.readouterr().out == "no fault is running\n"


def test_the_scenarios_are_listed(capsys: pytest.CaptureFixture[str]) -> None:
    scenario = {
        "name": "db_outage",
        "target": "orders-db",
        "description": "shop-orders loses its database (Toxiproxy)",
        "duration_s": 60,
        "params": {},
    }
    controller = FakeController(lambda _: httpx.Response(200, json=[scenario]))

    assert main(["scenarios"], controller.transport()) == 0

    assert capsys.readouterr().out == (
        "db_outage       orders-db          60 s  shop-orders loses its database (Toxiproxy)\n"
    )


CAMPAIGN = {
    "id": 3,
    "seed": 42,
    "scenarios": ["db_outage", "error_spike"],
    "gap_min_s": 300.0,
    "gap_max_s": 600.0,
    "duration_s": None,
    "plan": {
        "steps": [
            {"gap_before_s": 312.4, "scenario": "error_spike", "duration_s": 120.0},
            {"gap_before_s": 455.0, "scenario": "db_outage", "duration_s": 60.0},
        ],
        "final_gap_s": 401.2,
    },
    "started_at": "2026-12-16T10:00:00.000+00:00",
    "planned_end": "2026-12-16T10:22:28.600+00:00",
    "ended_at": None,
    "status": "running",
    "error": None,
}


def test_campaign_starts_one_and_shows_its_plan(capsys: pytest.CaptureFixture[str]) -> None:
    controller = FakeController(lambda _: httpx.Response(201, json=CAMPAIGN))

    code = main(
        ["campaign", "--count", "2", "--scenarios", "error_spike, db_outage", "--seed", "42"],
        controller.transport(),
    )

    assert code == 0
    body = {"count": 2, "seed": 42, "scenarios": ["error_spike", "db_outage"]}  # only those
    assert controller.asked == [("POST", "http://127.0.0.1:8120/campaigns", body)]
    assert capsys.readouterr().out == (
        "started  campaign 3: 2 faults, seed 42, 10:00:00 to about 10:22:28 UTC\n"
        "   1. after  312.4 s quiet: error_spike for 120 s\n"
        "   2. after  455.0 s quiet: db_outage for 60 s\n"
        "      then  401.2 s quiet\n"
    )


def test_campaign_can_follow_its_faults_to_the_end(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("chaos_controller.cli.time.sleep", lambda _: None)
    first = {**FAULT, "campaign_id": 3}
    second = {**first, "id": 8}
    ended_at = {"status": "ended", "ended_at": "2026-12-16T10:01:00.300+00:00"}
    finished = {"status": "ended", "ended_at": "2026-12-16T10:22:29.100+00:00"}
    answers = iter(
        [
            httpx.Response(201, json=CAMPAIGN),
            httpx.Response(200, json={**CAMPAIGN, "faults": []}),
            httpx.Response(200, json={**CAMPAIGN, "faults": [first]}),
            httpx.Response(200, json={**CAMPAIGN, "faults": [{**first, **ended_at}, second]}),
            httpx.Response(
                200,
                json={
                    **CAMPAIGN,
                    **finished,
                    "faults": [{**first, **ended_at}, {**second, **ended_at}],
                },
            ),
        ]
    )
    controller = FakeController(lambda _: next(answers))

    assert main(["campaign", "--wait"], controller.transport()) == 0

    assert capsys.readouterr().out.splitlines()[4:] == [
        "started  fault 7: db_outage on orders-db, 10:00:00 to 10:01:00 UTC, campaign 3",
        "ended    fault 7: db_outage on orders-db, 10:00:00 to 10:01:00 UTC, campaign 3",
        "started  fault 8: db_outage on orders-db, 10:00:00 to 10:01:00 UTC, campaign 3",
        "ended    fault 8: db_outage on orders-db, 10:00:00 to 10:01:00 UTC, campaign 3",
        "ended    campaign 3: 2 faults, seed 42, 10:00:00 to 10:22:29 UTC",
    ]


def test_campaigns_are_listed_with_how_they_ended(capsys: pytest.CaptureFixture[str]) -> None:
    failed = {
        **CAMPAIGN,
        "id": 2,
        "status": "failed",
        "ended_at": "2026-12-16T09:10:00.000+00:00",
        "error": "fault 5 (error_spike): healing: shop-orders: 500",
    }
    controller = FakeController(lambda _: httpx.Response(200, json=[CAMPAIGN, failed]))

    assert main(["campaigns", "--limit", "2"], controller.transport()) == 0

    assert controller.asked == [("GET", "http://127.0.0.1:8120/campaigns?limit=2", None)]
    assert capsys.readouterr().out.splitlines() == [
        "running  campaign 3: 2 faults, seed 42, 10:00:00 to about 10:22:28 UTC",
        "failed   campaign 2: 2 faults, seed 42, 10:00:00 to 09:10:00 UTC"
        " (fault 5 (error_spike): healing: shop-orders: 500)",
    ]


def test_stop_campaign_ends_the_running_one(capsys: pytest.CaptureFixture[str]) -> None:
    stopped = {**CAMPAIGN, "status": "stopped", "ended_at": "2026-12-16T10:05:00.000+00:00"}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[CAMPAIGN])
        return httpx.Response(200, json=stopped)

    controller = FakeController(answer)

    assert main(["stop-campaign"], controller.transport()) == 0

    assert [(method, url) for method, url, _ in controller.asked] == [
        ("GET", "http://127.0.0.1:8120/campaigns?limit=1"),
        ("POST", "http://127.0.0.1:8120/campaigns/3/stop"),
    ]
    assert capsys.readouterr().out == (
        "stopped  campaign 3: 2 faults, seed 42, 10:00:00 to 10:05:00 UTC\n"
    )


def test_stop_campaign_with_none_running(capsys: pytest.CaptureFixture[str]) -> None:
    ended = {**CAMPAIGN, "status": "ended", "ended_at": "2026-12-16T10:22:29.100+00:00"}
    controller = FakeController(lambda _: httpx.Response(200, json=[ended]))

    assert main(["stop-campaign"], controller.transport()) == 0

    assert len(controller.asked) == 1  # nothing to stop
    assert capsys.readouterr().out == "no campaign is running\n"


def test_client_commands_need_the_fault_token(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FAULT_TOKEN")

    assert main(["faults"]) == 2

    assert "FAULT_TOKEN is not set" in capsys.readouterr().err


def test_migrate_brings_the_database_up_to_date(
    database: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", database.url)

    assert main(["migrate"]) == 0

    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["msg"] == "database migrated"
    assert line["revision"] == "0002"
    assert "platform-test" not in line["database"]  # no password in logs


def test_the_server_refuses_to_start_without_a_valid_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FAULT_TOKEN", "short")

    assert main(["serve"]) == 2

    [line] = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert line["msg"] == "invalid settings"
    assert "FAULT_TOKEN" in line["detail"]
    assert "short" not in json.dumps(line)  # the token's value is never logged
