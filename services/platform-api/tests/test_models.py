"""GET /api/models (MLflow's registered models, their champion and versions, and what the
detector runs) and GET /api/model-events (what it ran, from when, and how new versions
fared)."""

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_testing import (
    FakeMlflow,
    Logged,
    Rows,
    at,
    iso,
    model_version,
    problem,
    registered_model,
)
from detector import store as detector
from detector.model_events import KINDS

WINDOWS_TAGS = {
    "model": "pca",
    "title": "PCA residual",
    "sha256": "ad41d2e2",
    "threshold.shop-orders": "2.00047",
    "dev_faults_caught": "11/12",
}
HDFS_TAGS = {"title": "LogBERT-lite", "val_f1": "0.9827", "test_f1": "0.9165", "threshold": "0.5"}


@pytest.fixture
def registry(mlflow: FakeMlflow) -> FakeMlflow:
    mlflow.models = [
        registered_model("shop_windows", {"champion": 2}),
        registered_model("hdfs_v1_detector", {"champion": 3, "challenger": 1}),
    ]
    mlflow.versions = [
        model_version("shop_windows", 1, {**WINDOWS_TAGS, "dev_faults_caught": "9/9"}),
        model_version("shop_windows", 2, WINDOWS_TAGS),
        model_version("hdfs_v1_detector", 1, {"title": "PCA residual"}),
        model_version("hdfs_v1_detector", 3, HDFS_TAGS),
    ]
    return mlflow


def _event(kind: str, version: int | None, minutes: float, **fields: Any) -> dict[str, Any]:
    return {"at": at(minutes), "model": "shop_windows", "kind": kind, "version": version, **fields}


def test_models_have_their_champion_versions_and_metrics(
    viewer: TestClient, rows: Rows, registry: FakeMlflow
) -> None:
    answer = viewer.get("/api/models")

    assert answer.status_code == 200
    hdfs, windows = answer.json()["items"]
    assert (hdfs["name"], hdfs["champion"]) == ("hdfs_v1_detector", 3)
    assert hdfs["aliases"] == {"champion": 3, "challenger": 1}
    assert [(item["version"], item["aliases"]) for item in hdfs["versions"]] == [
        (3, ["champion"]),
        (1, ["challenger"]),
    ]
    newest = hdfs["versions"][0]
    assert newest["metrics"] == {"val_f1": "0.9827", "test_f1": "0.9165"}
    assert newest["tags"] == {"title": "LogBERT-lite", "threshold": "0.5"}
    assert newest["created_at"] == iso(datetime(2026, 12, 20, 23, 22, 45, 507000, UTC))
    assert (newest["status"], newest["run_id"]) == ("READY", "run3")
    assert windows["versions"][1]["metrics"] == {"dev_faults_caught": "9/9"}
    assert (hdfs["running"], windows["running"]) == (None, None)  # the detector never ran


def test_running_is_the_version_the_detector_last_took(
    viewer: TestClient, rows: Rows, registry: FakeMlflow
) -> None:
    rows.add(
        detector.model_events,
        _event("loaded", 1, 0, sha256="d6f98fba"),
        _event("swapped", 2, 10, previous=1),
        _event("refused", 3, 20, detail="VersionError: windows.json does not match"),
        {"at": at(30), "model": "shop_traces", "kind": "cached", "version": 1},
    )

    windows = viewer.get("/api/models").json()["items"][1]

    # The refused version never judged: the swapped one still does.
    assert windows["running"] == {"version": 2, "since": iso(at(10)), "took": "swapped"}


def test_without_mlflow_the_models_are_unavailable_and_the_log_says_why(
    viewer: TestClient, rows: Rows, mlflow: FakeMlflow, logged: Logged
) -> None:
    mlflow.down = True
    logged.clear()

    answer = viewer.get("/api/models")

    assert (answer.status_code, answer.json()) == (
        503,
        problem(503, "model registry not reachable"),
    )
    warning = next(line for line in logged.lines() if line["msg"] == "model registry not reachable")
    assert warning["level"] == "warn"
    assert warning["url"] == "http://mlflow.test"
    assert "connection refused" in warning["reason"]


def test_model_events_come_newest_first_a_page_at_a_time(viewer: TestClient, rows: Rows) -> None:
    rows.add(
        detector.model_events,
        _event("loaded", 1, 0),
        _event("swapped", 2, 10, previous=1),
        _event("refused", 3, 20, detail="VersionError: windows.json does not match"),
    )
    first = viewer.get("/api/model-events", params={"limit": 2}).json()
    last = viewer.get("/api/model-events", params={"limit": 2, "cursor": first["next"]}).json()

    assert [item["kind"] for item in first["items"]] == ["refused", "swapped"]
    assert ([item["kind"] for item in last["items"]], last["next"]) == (["loaded"], None)
    swapped = first["items"][1]
    assert {key: value for key, value in swapped.items() if key != "event_id"} == {
        "at": iso(at(10)),
        "model": "shop_windows",
        "kind": "swapped",
        "version": 2,
        "sha256": None,
        "previous": 1,
        "detail": None,
    }


def test_every_kind_of_event_is_answered(viewer: TestClient, rows: Rows) -> None:
    """One that the detector or logad stores and the API does not know would fail the page."""
    rows.add(detector.model_events, *(_event(kind, 2, n) for n, kind in enumerate(KINDS)))

    answer = viewer.get("/api/model-events")

    assert answer.status_code == 200
    assert [item["kind"] for item in answer.json()["items"]] == list(reversed(KINDS))
    for kind in KINDS:
        only = viewer.get("/api/model-events", params={"kind": kind}).json()
        assert [item["kind"] for item in only["items"]] == [kind]


def test_a_version_on_trial_or_promoted_does_not_run_yet(
    viewer: TestClient, rows: Rows, registry: FakeMlflow
) -> None:
    """Only the detector's own word says what runs."""
    rows.add(
        detector.model_events,
        _event("loaded", 1, 0),
        _event("passed", 2, 5),
        _event("shadow", 2, 6, detail="beside version 1"),
        _event("promoted", 2, 10, previous=1),
    )

    windows = viewer.get("/api/models").json()["items"][1]

    assert windows["running"] == {"version": 1, "since": iso(at(0)), "took": "loaded"}


@pytest.mark.parametrize(
    ("params", "kinds"),
    [
        ({"model": "shop_traces"}, ["cached"]),
        ({"kind": "loaded"}, ["loaded"]),
        ({"model": "shop_windows", "kind": "cached"}, []),
    ],
)
def test_model_events_filtered(
    viewer: TestClient, rows: Rows, params: dict[str, str], kinds: list[str]
) -> None:
    rows.add(
        detector.model_events,
        _event("loaded", 1, 0),
        {"at": at(5), "model": "shop_traces", "kind": "cached", "version": 1},
    )
    answer = viewer.get("/api/model-events", params=params)
    assert [item["kind"] for item in answer.json()["items"]] == kinds


@pytest.mark.parametrize("params", [{"kind": "deleted"}, {"cursor": "nope"}, {"model": "m" * 33}])
def test_a_bad_model_events_query_is_refused(
    viewer: TestClient, rows: Rows, params: dict[str, str]
) -> None:
    assert viewer.get("/api/model-events", params=params).status_code == 422
