"""Tests for MLflow logging, against a throwaway local store: no server needed."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import mlflow
import numpy as np
import polars as pl
import pytest

from logad.cli import main
from logad.evaluate import ModelReport, evaluate_model
from logad.tracking import (
    flatten,
    git_commit,
    log_evaluation,
    model_files,
    server_is_up,
    tracking_uri,
)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A local MLflow store in a temp folder (MLflow 3 refuses one unless allowed)."""
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    return (tmp_path / "mlruns").as_uri()


def _report(model: str, supervised: bool = False) -> ModelReport:
    y = np.array([False, True, False, True])
    scores = np.array([0.1, 0.9, 0.2, 0.8])
    info = {"model": model, "title": model.upper(), "supervised": supervised}
    info |= {"default_threshold": 0.5, "default_rule": "half"}
    return evaluate_model(info, y, scores, y, scores)


# ---------------------------------------------------------------- helpers


def test_flatten_turns_nested_settings_into_dotted_names() -> None:
    nested = {"parse": {"sim_th": 0.9}, "models": {"pca": {"variance": 0.95}}, "seed": 1}

    assert flatten(nested) == {"parse.sim_th": 0.9, "models.pca.variance": 0.95, "seed": 1}


def test_tracking_is_off_without_a_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    assert tracking_uri() is None
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "")
    assert tracking_uri() is None
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:5000")
    assert tracking_uri() == "http://127.0.0.1:5000"


@pytest.fixture
def health_server() -> Iterator[str]:
    """A tiny HTTP server that answers /health like MLflow does."""

    class Health(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200 if self.path == "/health" else 404)
            self.end_headers()
            self.wfile.write(b"OK")

        def log_message(self, *args: object) -> None:  # keep test output quiet
            pass

    server = HTTPServer(("127.0.0.1", 0), Health)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_a_server_that_answers_its_health_check_is_up(health_server: str) -> None:
    assert server_is_up(health_server)
    assert server_is_up(health_server + "/")


def test_a_port_nobody_listens_on_is_down() -> None:
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = server.server_port
    server.server_close()  # the port is now free: connections are refused

    assert not server_is_up(f"http://127.0.0.1:{port}")


def test_non_http_stores_need_no_health_check(store: str) -> None:
    assert server_is_up(store)


def test_git_commit_is_a_full_hash_or_unknown() -> None:
    commit = git_commit()

    assert commit is None or len(commit) == 40


def test_an_image_says_itself_which_commit_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_COMMIT", "c" * 40)
    assert git_commit() == "c" * 40
    monkeypatch.setenv("GIT_COMMIT", "")  # an image that was built by hand
    assert git_commit() != ""


# ---------------------------------------------------------------- logging


def test_one_parent_run_and_one_child_run_per_model(store: str, tmp_path: Path) -> None:
    page = tmp_path / "benchmark.md"
    page.write_text("# benchmark\n", encoding="utf-8")
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    (model_dir / "a.joblib").write_bytes(b"model")
    trained: list[dict[str, Any]] = [
        {"model": "a", "params": {"k": 1}, "fit_seconds": 1.5, "train_sessions": 10},
        {"model": "b", "params": {}},
    ]

    run_id = log_evaluation(
        [_report("a"), _report("b", supervised=True)],
        trained,
        uri=store,
        experiment="exp",
        params={"models": {"a": {"k": 1}}},
        files=[page],
        model_dirs=[tmp_path / "empty", model_dir],
    )

    mlflow.set_tracking_uri(store)
    runs = {
        r.info.run_name: r
        for r in mlflow.search_runs(experiment_names=["exp"], output_format="list")
    }
    assert set(runs) == {"exp pipeline", "a", "b"}
    parent, a, b = runs["exp pipeline"], runs["a"], runs["b"]
    assert parent.info.run_id == run_id
    assert parent.data.params == {"models.a.k": "1"}
    assert parent.data.tags["dataset"] == "exp"
    assert a.data.tags["mlflow.parentRunId"] == run_id
    assert a.data.params == {"k": "1"}
    assert a.data.metrics["test_f1"] == 1.0
    assert a.data.metrics["fit_seconds"] == 1.5
    assert "default_rule_test_f1" in a.data.metrics
    assert (a.data.tags["supervised"], b.data.tags["supervised"]) == ("false", "true")
    client = mlflow.MlflowClient(store)
    assert [f.path for f in client.list_artifacts(run_id)] == ["benchmark.md"]
    assert [f.path for f in client.list_artifacts(a.info.run_id, "model")] == ["model/a.joblib"]
    assert client.list_artifacts(b.info.run_id) == []  # b has no model file


def test_a_models_files_are_the_ones_named_after_it(tmp_path: Path) -> None:
    baselines, deep = tmp_path / "baselines", tmp_path / "deep"
    for folder, names in (
        (baselines, ["pca.joblib", "iforest.joblib", "train_summary.json"]),
        (deep, ["deeplog.pt", "deeplog.json", "train_summary.json"]),
    ):
        folder.mkdir()
        for name in names:
            (folder / name).write_bytes(b"x")

    assert model_files([baselines, deep], "pca") == [baselines / "pca.joblib"]
    assert model_files([baselines, deep], "deeplog") == [deep / "deeplog.json", deep / "deeplog.pt"]
    assert model_files([baselines, deep], "unknown") == []


# ---------------------------------------------------------------- command line


def _evaluate_args(tmp_path: Path) -> list[str]:
    """Synthetic scores and a train summary, and the evaluate arguments that use them."""
    rng = np.random.default_rng(3)
    n = 200
    is_anomaly = rng.random(n) < 0.15
    pl.DataFrame(
        {
            "session_id": [f"blk_{i}" for i in range(n)],
            "split": ["val"] * 100 + ["test"] * 100,
            "is_anomaly": is_anomaly,
            "score_m": is_anomaly + rng.normal(scale=0.4, size=n),
        }
    ).write_parquet(tmp_path / "scores.parquet")
    summary = [{"model": "m", "title": "M", "supervised": False, "params": {"k": 2}}]
    (tmp_path / "train_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return [
        "evaluate",
        f"--scores={tmp_path / 'scores.parquet'}",
        f"--summary={tmp_path / 'train_summary.json'}",
        f"--out-dir={tmp_path / 'reports'}",
        f"--benchmark={tmp_path / 'docs' / 'benchmark.md'}",
        f"--figure={tmp_path / 'docs' / 'img' / 'pr.png'}",
        f"--model-dir={tmp_path / 'models'}",
    ]


def test_evaluate_logs_to_mlflow_when_a_uri_is_set(
    store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)

    assert main(_evaluate_args(tmp_path)) == 0

    mlflow.set_tracking_uri(store)
    runs = mlflow.search_runs(experiment_names=["hdfs_v1"], output_format="list")
    assert sorted(r.info.run_name for r in runs) == ["hdfs_v1 pipeline", "m"]


def test_evaluate_with_no_track_logs_nothing(
    store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)

    assert main([*_evaluate_args(tmp_path), "--no-track"]) == 0

    mlflow.set_tracking_uri(store)
    assert mlflow.get_experiment_by_name("hdfs_v1") is None
    assert (tmp_path / "reports" / "metrics.json").is_file()  # the files are still written
