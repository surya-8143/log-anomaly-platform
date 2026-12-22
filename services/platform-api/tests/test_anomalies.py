"""GET /api/anomalies: the newest first, a page at a time, filtered by service, kind and span."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_testing import Rows, anomaly, at, iso
from detector import store as detector

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"


def _ids(viewer: TestClient, **params: Any) -> list[str]:
    answer = viewer.get("/api/anomalies", params=params)
    assert answer.status_code == 200, answer.text
    return [item["anomaly_id"] for item in answer.json()["items"]]


def test_anomalies_come_newest_first_with_every_field(viewer: TestClient, rows: Rows) -> None:
    rows.add(
        detector.anomalies,
        anomaly("a1", at(0)),
        anomaly("a3", at(2)),
        anomaly(
            "a2", at(1), kind="trace", services=("shop-storefront", "shop-orders"), trace_id=TRACE
        ),
    )

    body = viewer.get("/api/anomalies").json()

    assert [item["anomaly_id"] for item in body["items"]] == ["a3", "a2", "a1"]
    assert body["next"] is None
    assert body["items"][1] == {
        "anomaly_id": "a2",
        "kind": "trace",
        "detected_at": iso(at(2.5)),
        "start_at": iso(at(1)),
        "end_at": iso(at(1.01)),
        "services": ["shop-storefront", "shop-orders"],
        "trace_id": TRACE,
        "score": None,
        "threshold": None,
        "lines": 12,
        "errors": 3,
        "keys": ["k1", "k2"],
        "unseen": [{"key": "k2", "lines": 2}],
        "model": "shop_traces",
        "model_version": 3,
    }


def test_anomalies_of_one_minute_come_by_id(viewer: TestClient, rows: Rows) -> None:
    rows.add(detector.anomalies, *[anomaly(name, at(0)) for name in ("b", "a", "c")])
    assert _ids(viewer) == ["c", "b", "a"]


def test_pages_neither_repeat_nor_skip_an_anomaly_when_newer_ones_arrive(
    viewer: TestClient, rows: Rows
) -> None:
    rows.add(detector.anomalies, *[anomaly(f"a{n}", at(n)) for n in range(5)])
    first = viewer.get("/api/anomalies", params={"limit": 2}).json()
    assert [item["anomaly_id"] for item in first["items"]] == ["a4", "a3"]

    rows.add(detector.anomalies, anomaly("a5", at(5)), anomaly("a6", at(6)))  # meanwhile

    second = viewer.get("/api/anomalies", params={"limit": 2, "cursor": first["next"]}).json()
    assert [item["anomaly_id"] for item in second["items"]] == ["a2", "a1"]
    last = viewer.get("/api/anomalies", params={"limit": 2, "cursor": second["next"]}).json()
    assert ([item["anomaly_id"] for item in last["items"]], last["next"]) == (["a0"], None)


@pytest.mark.parametrize(
    ("params", "found"),
    [
        ({"service": "shop-payments"}, ["t2", "w1"]),
        ({"service": "shop-storefront"}, ["t2"]),
        ({"kind": "window"}, ["w3", "w1"]),
        ({"kind": "trace", "service": "shop-orders"}, []),
        ({"since": iso(at(1)), "until": iso(at(3))}, ["t2", "w1"]),  # until: not included
        ({"since": iso(at(2))}, ["w3", "t2"]),
    ],
)
def test_anomalies_filtered(
    viewer: TestClient, rows: Rows, params: dict[str, str], found: list[str]
) -> None:
    rows.add(
        detector.anomalies,
        anomaly("w1", at(1), services=("shop-payments",)),
        anomaly(
            "t2", at(2), kind="trace", services=("shop-storefront", "shop-payments"), trace_id=TRACE
        ),
        anomaly("w3", at(3)),
    )
    assert _ids(viewer, **params) == found


@pytest.mark.parametrize(
    "params",
    [
        {"limit": "0"},
        {"limit": "201"},
        {"kind": "minute"},
        {"service": "s" * 65},
        {"cursor": "c" * 513},
        {"cursor": "not a cursor"},
        {"since": iso(at(1)), "until": iso(at(1))},
    ],
)
def test_a_bad_query_is_refused(viewer: TestClient, rows: Rows, params: dict[str, str]) -> None:
    assert viewer.get("/api/anomalies", params=params).status_code == 422


def test_a_limit_of_200_is_fine(viewer: TestClient, rows: Rows) -> None:
    assert viewer.get("/api/anomalies", params={"limit": "200"}).status_code == 200
