"""GET /api/incidents (the newest first, filtered, a page at a time) and GET
/api/incidents/{incident_id} (its timeline, anomalies, templates, sample logs and the chaos
faults its anomalies meet)."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_testing import FakeController, Rows, at, fault_row, incident, iso, line, problem
from chaos_controller import store as chaos
from correlator import store as correlator

SAMPLE = "4bf92f3577b34da6a3ce929d0e0e4736"
OTHER = "00f067aa0ba902b7a3ce929d0e0e4736"


def _ids(viewer: TestClient, **params: Any) -> list[str]:
    answer = viewer.get("/api/incidents", params=params)
    assert answer.status_code == 200, answer.text
    return [item["incident_id"] for item in answer.json()["items"]]


@pytest.fixture
def three(rows: Rows) -> Rows:
    rows.add(
        correlator.incidents,
        incident("i1", at(0), at(5), severity="minor"),
        incident(
            "i2", at(10), at(20), severity="critical", services=("shop-payments", "shop-orders")
        ),
        incident("i3", at(30), at(31), status="open", severity="major"),
    )
    return rows


@pytest.mark.parametrize(
    ("params", "found"),
    [
        ({}, ["i3", "i2", "i1"]),
        ({"status": "resolved"}, ["i2", "i1"]),
        ({"status": "open"}, ["i3"]),
        ({"severity": "critical"}, ["i2"]),
        ({"service": "shop-payments"}, ["i2"]),
        ({"service": "shop-orders", "severity": "minor"}, ["i1"]),
        ({"since": iso(at(10)), "until": iso(at(30))}, ["i2"]),
    ],
)
def test_incidents_come_newest_first_filtered(
    viewer: TestClient, three: Rows, params: dict[str, str], found: list[str]
) -> None:
    assert _ids(viewer, **params) == found


def test_incidents_come_a_page_at_a_time(viewer: TestClient, three: Rows) -> None:
    first = viewer.get("/api/incidents", params={"limit": 2}).json()
    last = viewer.get("/api/incidents", params={"limit": 2, "cursor": first["next"]}).json()
    assert [item["incident_id"] for item in first["items"]] == ["i3", "i2"]
    assert ([item["incident_id"] for item in last["items"]], last["next"]) == (["i1"], None)


def test_an_incident_in_the_list_has_its_summary(viewer: TestClient, three: Rows) -> None:
    (item,) = viewer.get("/api/incidents", params={"severity": "critical"}).json()["items"]
    assert item == {
        "incident_id": "i2",
        "status": "resolved",
        "severity": "critical",
        "started_at": iso(at(10)),
        "last_end_at": iso(at(20)),
        "detected_at": iso(at(11.5)),
        "opened_at": iso(at(10) + timedelta(seconds=91)),
        "resolved_at": iso(at(25)),
        "services": ["shop-payments", "shop-orders"],
        "silent_services": [],
        "error_services": ["shop-payments"],
        "windows": 2,
        "traces": 0,
    }


@pytest.mark.parametrize("params", [{"status": "closed"}, {"severity": "high"}])
def test_an_unknown_status_or_severity_is_refused(
    viewer: TestClient, three: Rows, params: dict[str, str]
) -> None:
    assert viewer.get("/api/incidents", params=params).status_code == 422


def _took(anomaly_id: str, start: datetime, kind: str = "window") -> dict[str, Any]:
    window = kind == "window"
    return {
        "anomaly_id": anomaly_id,
        "incident_id": "i1",
        "kind": kind,
        "start_at": start,
        "end_at": start + timedelta(minutes=1) if window else at(5),
        "services": ["shop-orders"],
        "trace_id": None if window else SAMPLE,
        "score": 0.9 if window else None,
        "threshold": 0.5 if window else None,
        "lines": 12,
        "errors": 3,
        "detected_at": start + timedelta(seconds=90),
        "joined_at": start + timedelta(minutes=2),
    }


@pytest.fixture
def detailed(rows: Rows) -> Rows:
    rows.add(
        correlator.incidents,
        incident(
            "i1",
            at(0),
            at(5),
            severity="major",
            services=("shop-orders", "shop-payments"),
            sample_traces=[SAMPLE],
        ),
    )
    rows.add(correlator.incident_anomalies, _took("a2", at(2), "trace"), _took("a1", at(0)))
    rows.add(
        correlator.incident_events,
        {"incident_id": "i1", "kind": "opened", "severity": "minor", "at": at(1.5)},
        {
            "incident_id": "i1",
            "kind": "escalated",
            "severity": "major",
            "at": at(3.5),
            "notified_at": at(3.6),
            "notification": "sent",
        },
    )
    rows.logs(
        line(at(1), trace_id=SAMPLE),  # its sample
        line(
            at(1.5),
            "shop-payments",
            "payment declined",
            template_id=2,
            severity="error",
            trace_id=SAMPLE,
        ),
        line(at(2), trace_id=OTHER),  # another request: counted, not a sample
        line(at(4), message="order failed", template_id=4, severity="fatal"),
        line(at(5), message="order failed", template_id=4, severity="error"),  # its last end: in
        line(at(3), "shop-storefront", "page served", template_id=3, severity="error"),  # not its
        line(at(-1), message="order failed", template_id=4, severity="error", trace_id=SAMPLE),
        line(at(6), message="order failed", template_id=4, severity="error", trace_id=SAMPLE),
        templates={1: "order placed", 2: "payment declined", 3: "page served", 4: "order failed"},
    )
    return rows


def test_an_incidents_detail_has_its_timeline_and_anomalies_in_order(
    viewer: TestClient, detailed: Rows
) -> None:
    detail = viewer.get("/api/incidents/i1").json()

    assert detail["incident_id"] == "i1"
    assert detail["unseen"] == [{"key": "k2", "lines": 4}]
    assert detail["sample_traces"] == [SAMPLE]
    assert detail["timeline"] == [
        {"kind": "opened", "severity": "minor", "at": iso(at(1.5)), "notification": None},
        {"kind": "escalated", "severity": "major", "at": iso(at(3.5)), "notification": "sent"},
    ]
    assert [(item["anomaly_id"], item["kind"]) for item in detail["anomalies"]] == [
        ("a1", "window"),
        ("a2", "trace"),
    ]
    assert detail["anomalies"][1]["joined_at"] == iso(at(4))


def test_an_incidents_detail_has_its_services_logs_in_its_span(
    viewer: TestClient, detailed: Rows
) -> None:
    detail = viewer.get("/api/incidents/i1").json()

    assert [
        (item["template_id"], item["template"], item["lines"]) for item in detail["templates"]
    ] == [
        (1, "order placed", 2),
        (4, "order failed", 2),
        (2, "payment declined", 1),
    ]
    assert [(item["time"], item["service"]) for item in detail["sample_logs"]] == [
        (iso(at(1)), "shop-orders"),
        (iso(at(1.5)), "shop-payments"),
    ]
    assert [(item["time"], item["severity"]) for item in detail["error_logs"]] == [
        (iso(at(1.5)), "error"),
        (iso(at(4)), "fatal"),
        (iso(at(5)), "error"),
    ]
    sample = detail["sample_logs"][1]
    assert set(sample) == {
        "time",
        "event_id",
        "service",
        "severity",
        "template_id",
        "message",
        "attributes",
        "trace_id",
        "span_id",
    }
    assert (sample["message"], sample["trace_id"]) == ("payment declined", SAMPLE)


def test_an_incident_with_no_sample_traces_has_no_sample_logs(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(correlator.incidents, incident("i1", at(0), at(5)))
    rows.logs(line(at(1), trace_id=SAMPLE), templates={1: "order placed"})
    detail = viewer.get("/api/incidents/i1").json()
    assert (detail["sample_logs"], detail["timeline"], detail["anomalies"]) == ([], [], [])
    assert [item["lines"] for item in detail["templates"]] == [1]


def test_an_unknown_incident_is_not_found(viewer: TestClient, rows: Rows) -> None:
    answer = viewer.get("/api/incidents/nope")
    assert (answer.status_code, answer.json()) == (404, problem(404, "no such incident"))


def _faults(viewer: TestClient) -> list[dict[str, Any]]:
    answer = viewer.get("/api/incidents/i1")
    assert answer.status_code == 200, answer.text
    faults: list[dict[str, Any]] = answer.json()["faults"]
    return faults


def test_an_incidents_ground_truth_is_the_faults_its_anomalies_meet(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(correlator.incidents, incident("i1", at(0), at(10)), incident("i2", at(-9), at(-8)))
    rows.add(
        correlator.incident_anomalies,
        _took("a1", at(2)),  # the minute [2, 3), taken at 4
        _took("a2", at(4)),  # the minute [4, 5), taken at 6
        _took("a3", at(3), "trace"),  # a request from 3 to 5, taken at 5
        {**_took("b1", at(-9)), "incident_id": "i2"},  # another incident's: fault 1's
    )
    rows.add(
        chaos.faults,
        fault_row(1, at(-10)),  # its span ended at -7: long before
        fault_row(2, at(0.5)),  # in place from 0.5, its span to 3.5: a1 and a3
        fault_row(3, at(2), started_at=None, ended_at=None, status="failed"),  # never injected
        fault_row(4, at(4.5), ended_at=None, status="running"),  # still in place: a2 and a3
    )

    found = _faults(viewer)

    assert [(item["id"], item["signals"], item["first_joined_at"]) for item in found] == [
        (2, 2, iso(at(4))),
        (4, 2, iso(at(5))),
    ]
    assert found[0]["until"] == iso(at(0.5) + timedelta(seconds=180.3))
    assert found[1]["until"] is None
    assert found[0]["scenario"] == "db_outage"
    assert found[0]["started_at"] == iso(at(0.5) + timedelta(seconds=0.25))
    assert found[0]["started_by"] is None


MS = timedelta(milliseconds=1)


@pytest.mark.parametrize(
    ("kind", "started", "ended", "met"),
    [
        ("window", at(3), at(10), False),  # the minute [2, 3) ends as the fault starts
        ("window", at(3) - MS, at(10), True),
        ("trace", at(5), at(10), True),  # the request's last line, at 5, is in
        ("trace", at(5) + MS, at(10), False),
        ("window", at(-1), at(0), True),  # starts at 2, as the span ends: 2 min after healed
        ("window", at(-1), at(0) - MS, False),
    ],
)
def test_a_fault_meets_an_anomaly_by_adr_0043s_rule(
    viewer: TestClient,
    rows: Rows,
    kind: str,
    started: datetime,
    ended: datetime,
    met: bool,
) -> None:
    rows.add(correlator.incidents, incident("i1", at(0), at(10)))
    rows.add(correlator.incident_anomalies, _took("a1", at(2), kind))
    rows.add(chaos.faults, fault_row(1, at(-2), started_at=started, ended_at=ended))

    assert [item["id"] for item in _faults(viewer)] == ([1] if met else [])


def test_a_fault_started_through_the_api_says_who_started_it(
    viewer: TestClient, rows: Rows, controller: FakeController
) -> None:
    rows.add(correlator.incidents, incident("i1", at(0), at(10)))
    rows.add(correlator.incident_anomalies, _took("a1", at(2)), _took("a2", at(3)))
    rows.add(chaos.faults, fault_row(1, at(1.5)))
    start = viewer.post("/api/chaos/faults", json={"scenario": "db_outage"})
    assert start.status_code == 201, start.text  # the API started fault 1

    [fault] = _faults(viewer)

    assert (fault["id"], fault["started_by"], fault["signals"]) == (1, "viewer", 2)
