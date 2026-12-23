"""The Models page's drift chart: GET /api/drift/scores (ADR 0067), each service's scores as
shares of its threshold, in bins, over the minutes outside every chaos fault's span."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_testing import Rows, at, fault_row, iso, problem, score
from chaos_controller import store as chaos
from detector import store as detector

DAY = timedelta(days=1)


def _bins(viewer: TestClient, **params: Any) -> list[dict[str, Any]]:
    answer = viewer.get("/api/drift/scores", params=params)
    assert answer.status_code == 200, answer.text
    items: list[dict[str, Any]] = answer.json()["items"]
    return items


def test_with_nothing_scored_there_is_no_drift(viewer: TestClient, rows: Rows) -> None:
    drift = viewer.get("/api/drift/scores").json()
    assert (drift["items"], drift["step_s"]) == ([], 3600)


def test_the_drift_is_the_week_up_to_the_newest_minute_in_hours(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(detector.window_scores, score(at(-8 * 24 * 60)), score(at(-30)), score(at(0)))

    drift = viewer.get("/api/drift/scores").json()

    # Until the newest minute's end; since a week before, back to the start of its hour.
    assert (drift["since"], drift["until"], drift["step_s"]) == (
        iso(at(0) - 7 * DAY),
        iso(at(1)),
        3600,
    )
    assert [item["start_at"] for item in drift["items"]] == [iso(at(-60)), iso(at(0))]


def test_a_bin_has_its_minutes_median_95th_percentile_and_highest_against_the_threshold(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(
        detector.window_scores,
        *[score(at(n), "shop-orders", 0.1 * n, threshold=2.0) for n in range(9)],
        score(at(9), "shop-orders", 4.0, threshold=2.0),  # it alerts: twice its threshold
        score(at(10), "shop-orders", 0.3, threshold=0.3),  # its own threshold: at the line
        score(at(0), "shop-payments", 0.5, threshold=0.5),
    )

    orders, payments = _bins(viewer)

    # Shares: 0, 0.05, ... 0.4, then 2.0 and 1.0. Eleven minutes, interpolated as Postgres
    # does: the median is the sixth, the 95th percentile halfway from the tenth to the last.
    assert orders == {
        "start_at": iso(at(0)),
        "service": "shop-orders",
        "minutes": 11,
        "left_out": 0,
        "median": pytest.approx(0.25),
        "p95": pytest.approx(1.5),
        "highest": pytest.approx(2.0),
        "alerts": 2,
        "versions": [3],
    }
    assert (payments["service"], payments["median"], payments["alerts"]) == ("shop-payments", 1, 1)


def test_minutes_in_a_chaos_faults_span_are_left_out(viewer: TestClient, rows: Rows) -> None:
    rows.add(detector.window_scores, *[score(at(n), value=0.9) for n in range(30)])
    rows.add(
        chaos.faults,
        # Injected as minute 10 begins, healed a minute later: its span reaches 2 min past
        # that, into minute 13. Minute 9 ends as it starts: a window's end is not in it.
        fault_row(1, at(10), started_at=at(10)),
        fault_row(2, at(15), started_at=None, ended_at=None, status="failed"),  # never in place
        fault_row(3, at(25.5), ended_at=None, status="running"),  # still in place: 25 to 29
    )

    (only,) = _bins(viewer)

    assert (only["minutes"], only["left_out"], only["alerts"]) == (21, 9, 21)


def test_a_bin_wholly_in_a_fault_has_no_spread(viewer: TestClient, rows: Rows) -> None:
    rows.add(detector.window_scores, *[score(at(n)) for n in range(3)])
    rows.add(chaos.faults, fault_row(1, at(-1)))
    (only,) = _bins(viewer)
    assert only | {"start_at": None} == {
        "start_at": None,
        "service": "shop-orders",
        "minutes": 0,
        "left_out": 3,
        "median": None,
        "p95": None,
        "highest": None,
        "alerts": 0,
        "versions": [3],
    }


def test_a_bin_names_the_versions_that_scored_it(viewer: TestClient, rows: Rows) -> None:
    rows.add(
        detector.window_scores,
        score(at(0)),
        score(at(1)) | {"model_version": 2},
        score(at(2)) | {"model_version": None},  # from a folder: no version
    )
    (only,) = _bins(viewer)
    assert only["versions"] == [2, 3]


def test_bins_start_on_the_readers_whole_hours(viewer: TestClient, rows: Rows) -> None:
    rows.add(detector.window_scores, *[score(at(n)) for n in range(40)])

    # India is 5 h 30 min ahead of UTC: its whole hours are at half past in UTC.
    bins = _bins(viewer, offset_min=330)

    assert [(item["start_at"], item["minutes"]) for item in bins] == [
        (iso(at(-30)), 30),
        (iso(at(30)), 10),
    ]


@pytest.mark.parametrize(
    ("days", "step_h"),
    # At most 168 bins: 7 days of hours, 21 of 3 hours, 42 of 6, 84 of 12, then days.
    [(7, 1), (8, 3), (21, 3), (22, 6), (42, 6), (43, 12), (84, 12), (85, 24), (90, 24)],
)
def test_a_longer_span_comes_in_longer_bins(
    viewer: TestClient, rows: Rows, days: int, step_h: int
) -> None:
    span = {"since": iso(at(0) - days * DAY), "until": iso(at(0))}
    assert viewer.get("/api/drift/scores", params=span).json()["step_s"] == step_h * 3600


def test_days_start_on_the_readers_midnight(viewer: TestClient, rows: Rows) -> None:
    rows.add(detector.window_scores, score(at(0)))
    span = {"since": iso(at(0) - 89 * DAY), "until": iso(at(1)), "offset_min": 330}
    (only,) = _bins(viewer, **span)
    # T0 is 15:30 in India: its day began at 18:30 UTC the day before.
    assert only["start_at"] == iso(at(0) - timedelta(hours=15, minutes=30))


@pytest.mark.parametrize(
    ("params", "detail"),
    [
        ({"since": iso(at(0)), "until": iso(at(0))}, "since must be before until"),
        ({"since": iso(at(0) - 91 * DAY), "until": iso(at(0))}, "at most 90 days at a time"),
    ],
)
def test_a_span_backwards_or_too_long_is_refused(
    viewer: TestClient, rows: Rows, params: dict[str, str], detail: str
) -> None:
    answer = viewer.get("/api/drift/scores", params=params)
    assert (answer.status_code, answer.json()) == (422, problem(422, detail))


@pytest.mark.parametrize("offset", [-721, 841])
def test_an_offset_no_clock_has_is_refused(viewer: TestClient, rows: Rows, offset: int) -> None:
    assert viewer.get("/api/drift/scores", params={"offset_min": offset}).status_code == 422
