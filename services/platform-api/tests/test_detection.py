"""The Chaos Lab's watch: GET /api/chaos/faults/{fault_id} (ADR 0068), a fault with its
detection, the incidents that took a sign of it by ADR 0043's rule, and a verdict."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_testing import (
    FakeController,
    Rows,
    anomaly,
    at,
    fault_row,
    incident,
    iso,
    problem,
    score,
)
from chaos_controller import store as chaos
from correlator import store as correlator
from detector import store as detector


def _took(
    anomaly_id: str, incident_id: str, start: datetime, kind: str = "window"
) -> dict[str, Any]:
    """An anomaly an incident took: found 90 s after its start, taken 2 minutes after."""
    window = kind == "window"
    return {
        "anomaly_id": anomaly_id,
        "incident_id": incident_id,
        "kind": kind,
        "start_at": start,
        "end_at": start + timedelta(minutes=1 if window else 0.5),
        "services": ["shop-orders"],
        "trace_id": None if window else "4bf92f3577b34da6a3ce929d0e0e4736",
        "score": 0.9 if window else None,
        "threshold": 0.5 if window else None,
        "lines": 12,
        "errors": 3,
        "detected_at": start + timedelta(seconds=90),
        "joined_at": start + timedelta(minutes=2),
    }


def _watch(viewer: TestClient, fault_id: int = 1) -> dict[str, Any]:
    answer = viewer.get(f"/api/chaos/faults/{fault_id}")
    assert answer.status_code == 200, answer.text
    detail: dict[str, Any] = answer.json()
    return detail


def test_a_detected_fault_names_the_incidents_that_took_a_sign_of_it(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(
        correlator.incidents,
        incident("i2", at(2), at(21), status="open", severity="major"),
        incident("i1", at(3), at(4)),
    )
    rows.add(
        correlator.incident_anomalies,
        _took("a1", "i2", at(2)),  # the minute [2, 3): found at 3.5, taken at 4
        _took("a2", "i2", at(2.5), "trace"),  # found at 4, taken at 4.5
        _took("a3", "i2", at(4)),  # after the span: not a sign
        _took("b1", "i1", at(3), "trace"),  # a request from 3: found at 4.5, taken at 5
        _took("c1", "i2", at(20)),  # long after: a sign of the next fault
    )
    # Injected 0.25 s after 0.5, healed 60.3 s later: its span ends 120 s after, at 3.505.
    rows.add(chaos.faults, fault_row(2, at(0.5)), fault_row(3, at(19)))

    watch = _watch(viewer, 2)

    # The first to take a sign first, not in their IDs' order.
    assert [
        (i["incident_id"], i["status"], i["severity"], i["signals"], i["first_joined_at"])
        for i in watch["incidents"]
    ] == [("i2", "open", "major", 2, iso(at(4))), ("i1", "resolved", "minor", 1, iso(at(5)))]
    assert (watch["first_detected_at"], watch["first_joined_at"]) == (iso(at(3.5)), iso(at(4)))
    # From the injection to the first sign an incident took (ADR 0043): 3.5 min less 0.25 s.
    assert watch["time_to_detect_s"] == 209.75
    assert watch["verdict"] == "detected"
    assert watch["until"] == iso(at(0.5) + timedelta(seconds=180.3))
    assert (watch["id"], watch["scenario"], watch["started_by"]) == (2, "db_outage", None)


def test_a_fault_in_place_is_watched(viewer: TestClient, rows: Rows) -> None:
    rows.add(chaos.faults, fault_row(1, at(0), ended_at=None, status="running"))
    rows.add(detector.window_scores, score(at(30)))  # long after: still in place
    watch = _watch(viewer)
    assert (watch["verdict"], watch["until"], watch["incidents"]) == ("watching", None, [])
    assert (watch["first_joined_at"], watch["time_to_detect_s"]) == (None, None)
    assert watch["judged_until"] == iso(at(31))
    assert watch["judged_minutes"] == 1


@pytest.mark.parametrize(
    ("scored", "verdict"),
    [
        (None, "watching"),  # the detector has scored nothing
        (at(2), "watching"),  # the minute [2, 3): its span is still being judged
        (at(3), "missed"),  # [3, 4): a whole minute past the span, which ended at 3
    ],
)
def test_a_fault_is_missed_once_the_detector_scored_a_minute_past_its_span(
    viewer: TestClient, rows: Rows, scored: datetime | None, verdict: str
) -> None:
    rows.add(chaos.faults, fault_row(1, at(0), ended_at=at(1)))
    if scored is not None:
        rows.add(detector.window_scores, score(scored))
    assert _watch(viewer)["verdict"] == verdict


def test_a_fault_the_detector_never_judged_is_not_missed(viewer: TestClient, rows: Rows) -> None:
    # Healed at 1: its span ends at 3. Scored: the minute before it, and long after.
    rows.add(chaos.faults, fault_row(1, at(0), ended_at=at(1)))
    rows.add(detector.window_scores, score(at(-1)), score(at(30)))
    watch = _watch(viewer)
    assert (watch["verdict"], watch["judged_minutes"]) == ("unjudged", 0)


def test_the_minutes_judged_are_those_in_its_span_of_every_service(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(
        chaos.faults,
        fault_row(1, at(0), started_at=at(0), ended_at=at(1)),
        fault_row(2, at(10)),
    )
    rows.add(
        detector.window_scores,
        score(at(-1)),  # ends as the fault starts: not in its span
        score(at(0)),
        score(at(0), "shop-payments"),
        score(at(3)),  # starts as its span ends: in it
        score(at(4)),
        score(at(10)),  # the next fault's
    )
    watch = _watch(viewer)
    assert (watch["judged_minutes"], watch["verdict"]) == (3, "missed")


@pytest.mark.parametrize(
    ("status", "verdict"),
    [("starting", "starting"), ("failed", "failed"), ("aborted", "failed")],
)
def test_a_fault_not_injected_is_starting_or_failed(
    viewer: TestClient, rows: Rows, status: str, verdict: str
) -> None:
    rows.add(chaos.faults, fault_row(1, at(0), started_at=None, ended_at=None, status=status))
    rows.add(detector.window_scores, score(at(30)))
    assert _watch(viewer)["verdict"] == verdict


def test_a_fault_in_place_meets_every_sign_after_its_injection(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(correlator.incidents, incident("i1", at(10), at(11)))
    rows.add(correlator.incident_anomalies, _took("a1", "i1", at(10)))
    rows.add(chaos.faults, fault_row(1, at(0), ended_at=None, status="running"))
    watch = _watch(viewer)
    assert [i["incident_id"] for i in watch["incidents"]] == ["i1"]
    assert watch["time_to_detect_s"] == 10 * 60 + 120 - 0.25
    assert watch["verdict"] == "detected"


def test_a_sign_no_incident_took_is_not_a_detection(viewer: TestClient, rows: Rows) -> None:
    rows.add(detector.anomalies, anomaly("a1", at(0)))  # found, never taken
    rows.add(chaos.faults, fault_row(1, at(0)))
    watch = _watch(viewer)
    assert (watch["incidents"], watch["first_joined_at"], watch["verdict"]) == (
        [],
        None,
        "watching",
    )


@pytest.mark.parametrize(
    ("kind", "start", "meets"),
    [
        ("window", at(-1), False),  # the minute that ends as the fault starts
        ("trace", at(-0.5), True),  # a request whose last line is as it starts
        ("trace", at(-0.5) - timedelta(milliseconds=1), False),  # ... or just before
    ],
)
def test_a_sign_must_reach_the_injection(
    viewer: TestClient, rows: Rows, kind: str, start: datetime, meets: bool
) -> None:
    rows.add(correlator.incidents, incident("i1", at(-1), at(0)))
    rows.add(correlator.incident_anomalies, _took("a1", "i1", start, kind))
    rows.add(chaos.faults, fault_row(1, at(0), started_at=at(0)))
    assert len(_watch(viewer)["incidents"]) == int(meets)


def test_the_answer_says_when_it_was_checked(viewer: TestClient, rows: Rows) -> None:
    rows.add(chaos.faults, fault_row(1, at(0)))
    before = datetime.now().astimezone()
    checked = datetime.fromisoformat(_watch(viewer)["checked_at"])
    assert before - timedelta(seconds=1) <= checked <= before + timedelta(seconds=10)


def test_a_fault_started_through_the_api_says_who_started_it(
    viewer: TestClient, rows: Rows, controller: FakeController
) -> None:
    rows.add(chaos.faults, fault_row(1, at(0)))
    assert viewer.post("/api/chaos/faults", json={"scenario": "db_outage"}).status_code == 201
    assert _watch(viewer)["started_by"] == "viewer"


def test_no_such_fault(viewer: TestClient, rows: Rows) -> None:
    answer = viewer.get("/api/chaos/faults/7")
    assert (answer.status_code, answer.json()) == (404, problem(404, "no such fault"))
