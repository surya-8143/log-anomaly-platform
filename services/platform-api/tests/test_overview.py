"""The Overview page's data: GET /api/health (every service's newest scored minute, the newest
log line, the open incident) and GET /api/scores (scores over time, in bins)."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_testing import Rows, at, incident, iso, line, problem, score
from correlator import store as correlator
from detector import store as detector

SERVICES = ("shop-orders", "shop-payments")


def test_with_nothing_stored_the_health_is_empty(viewer: TestClient, rows: Rows) -> None:
    answer = viewer.get("/api/health")
    assert answer.status_code == 200
    assert answer.json() == {
        "minute": None,
        "services": [],
        "latest_log_at": None,
        "open_incident": None,
    }


def test_health_is_the_newest_minute_the_newest_line_and_the_open_incident(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(
        detector.window_scores,
        score(at(0), "shop-orders", 0.9),  # an alert, in a minute no longer the newest
        score(at(1), "shop-payments", 0.7, threshold=0.6, lines=0),  # silent, and alerting
        score(at(1), "shop-orders", 0.2),
    )
    rows.logs(line(at(1.5)), line(at(0.2)), templates={1: "order placed"})
    rows.add(
        correlator.incidents,
        incident("i-before", at(-30), at(-20)),
        incident("i-now", at(0), at(1), status="open", severity="critical"),
    )

    health = viewer.get("/api/health").json()

    assert health["minute"] == {
        "start_at": iso(at(1)),
        "end_at": iso(at(2)),
        "scored_at": iso(at(2.5)),
    }
    assert health["services"] == [
        {
            "service": "shop-orders",
            "score": 0.2,
            "threshold": 0.5,
            "alert": False,
            "lines": 10,
            "errors": 0,
            "model_version": 3,
        },
        {
            "service": "shop-payments",
            "score": 0.7,
            "threshold": 0.6,
            "alert": True,
            "lines": 0,
            "errors": 0,
            "model_version": 3,
        },
    ]
    assert health["latest_log_at"] == iso(at(1.5))
    assert health["open_incident"]["incident_id"] == "i-now"
    assert health["open_incident"]["severity"] == "critical"
    assert health["open_incident"]["resolved_at"] is None


def test_with_no_incident_open_the_health_says_so(viewer: TestClient, rows: Rows) -> None:
    rows.add(correlator.incidents, incident("i-before", at(-30), at(-20)))
    assert viewer.get("/api/health").json()["open_incident"] is None


def _minutes(first: int, last: int, **fields: Any) -> list[dict[str, Any]]:
    return [score(at(n), service, **fields) for n in range(first, last + 1) for service in SERVICES]


def test_scores_are_the_hour_up_to_the_newest_minute_unless_asked(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(detector.window_scores, *_minutes(-90, 0))

    scores = viewer.get("/api/scores").json()

    assert (scores["since"], scores["until"], scores["step_s"]) == (iso(at(-59)), iso(at(1)), 60)
    starts = [(item["start_at"], item["service"]) for item in scores["items"]]
    assert starts == [(iso(at(n)), service) for n in range(-59, 1) for service in SERVICES]


def test_scores_of_one_service(viewer: TestClient, rows: Rows) -> None:
    rows.add(detector.window_scores, *_minutes(-5, 0))
    items = viewer.get("/api/scores", params={"service": "shop-payments"}).json()["items"]
    assert {item["service"] for item in items} == {"shop-payments"}
    assert len(items) == 6


def test_a_long_span_comes_in_bins_of_its_minutes_highest_score_and_sums(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(
        detector.window_scores,
        *[score(at(n), "shop-orders", 0.1, lines=10) for n in range(16) if n not in (3, 5)],
        score(at(3), "shop-orders", 0.9, lines=10),  # it alerts
        score(at(5), "shop-orders", 0.2, lines=10, errors=4),
    )
    two_days = {"since": iso(at(0)), "until": iso(at(0) + timedelta(days=2))}

    scores = viewer.get("/api/scores", params=two_days).json()

    assert scores["step_s"] == 8 * 60  # 2,880 minutes in at most 360 bins
    assert scores["items"] == [
        {
            "start_at": iso(at(0)),
            "service": "shop-orders",
            "score": 0.9,
            "threshold": 0.5,
            "alert": True,
            "lines": 80,
            "errors": 4,
        },
        {
            "start_at": iso(at(8)),
            "service": "shop-orders",
            "score": 0.1,
            "threshold": 0.5,
            "alert": False,
            "lines": 80,
            "errors": 0,
        },
    ]


def test_bins_start_at_the_minute_of_since(viewer: TestClient, rows: Rows) -> None:
    rows.add(detector.window_scores, *_minutes(0, 20))
    half_past = {"since": iso(at(1.5)), "until": iso(at(1.5) + timedelta(days=2))}
    items = viewer.get("/api/scores", params=half_past).json()["items"]
    # Bins start at since's minute. Minute 1 begins before since: the first holds 2 to 8.
    assert [item["start_at"] for item in items[::2]] == [iso(at(1)), iso(at(9)), iso(at(17))]
    assert items[0]["lines"] == 7 * 10


@pytest.mark.parametrize(
    ("span", "detail"),
    [
        ({"since": iso(at(0)), "until": iso(at(0))}, "since must be before until"),
        (
            {"since": iso(at(0)), "until": iso(at(0) + timedelta(days=8))},
            "at most 7 days at a time",
        ),
    ],
)
def test_a_span_backwards_or_too_long_is_refused(
    viewer: TestClient, rows: Rows, span: dict[str, str], detail: str
) -> None:
    answer = viewer.get("/api/scores", params=span)
    assert (answer.status_code, answer.json()) == (422, problem(422, detail))


def test_a_time_with_no_zone_is_refused(viewer: TestClient, rows: Rows) -> None:
    assert viewer.get("/api/scores", params={"since": "2026-12-21T10:00:00"}).status_code == 422
