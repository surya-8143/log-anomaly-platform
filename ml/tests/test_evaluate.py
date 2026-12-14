"""Tests for the evaluation: threshold choice, metrics, bootstrap and the report files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from logad.evaluate import (
    Cost,
    OperatingPoint,
    SplitSize,
    best_f1_threshold,
    bootstrap_f1,
    evaluate_hdfs,
    evaluate_model,
    load_latency,
    load_scores,
    load_summaries,
    model_costs,
    render_benchmark,
    series_slots,
    trained_on,
)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------- operating point


def test_operating_point_counts_each_cell() -> None:
    y = np.array([True, True, True, False, False, False, False])
    scores = np.array([0.9, 0.8, 0.1, 0.7, 0.2, 0.1, 0.0])

    p = OperatingPoint.at(y, scores, threshold=0.5)  # flags 0.9, 0.8 and 0.7

    assert (p.tp, p.fp, p.fn, p.tn) == (2, 1, 1, 3)
    assert p.precision == pytest.approx(2 / 3)
    assert p.recall == pytest.approx(2 / 3)
    assert p.f1 == pytest.approx(2 / 3)
    assert p.false_alert_rate == pytest.approx(1 / 4)


def test_a_score_equal_to_the_threshold_is_flagged() -> None:
    p = OperatingPoint.at(np.array([True]), np.array([0.5]), threshold=0.5)

    assert p.tp == 1


def test_no_alerts_gives_zero_precision_not_an_error() -> None:
    p = OperatingPoint.at(np.array([True, False]), np.array([0.1, 0.2]), threshold=1.0)

    assert (p.precision, p.recall, p.f1) == (0.0, 0.0, 0.0)


# ---------------------------------------------------------------- threshold choice


def test_best_f1_threshold_by_hand() -> None:
    # Ranked: 0.8 (anomaly), 0.4 (normal), 0.35 (anomaly), 0.1 (normal).
    # Flag >= 0.8: F1 2/3. >= 0.4: 1/2. >= 0.35: 4/5 (best). >= 0.1: 2/3.
    y = np.array([False, False, True, True])
    scores = np.array([0.1, 0.4, 0.35, 0.8])

    threshold = best_f1_threshold(y, scores)

    assert threshold == pytest.approx((0.35 + 0.1) / 2)  # halfway down to the next score
    assert OperatingPoint.at(y, scores, threshold).f1 == pytest.approx(0.8)


def test_threshold_halfway_catches_a_slightly_lower_anomaly_elsewhere() -> None:
    y = np.array([False, True])
    threshold = best_f1_threshold(y, np.array([0.0, 1.0]))

    assert threshold == pytest.approx(0.5)
    assert OperatingPoint.at(np.array([True]), np.array([0.9]), threshold).tp == 1


def test_best_f1_threshold_needs_anomalies() -> None:
    with pytest.raises(ValueError, match="no anomalies"):
        best_f1_threshold(np.array([False, False]), np.array([0.1, 0.2]))


def test_the_test_split_never_moves_the_threshold() -> None:
    rng = np.random.default_rng(0)
    y_val = rng.random(500) < 0.1
    val_scores = y_val + rng.normal(scale=0.5, size=500)
    y_test = rng.random(500) < 0.1
    test_scores = rng.normal(size=500)
    model = {"model": "m"}

    first = evaluate_model(model, y_val, val_scores, y_test, test_scores)
    shuffled = evaluate_model(model, y_val, val_scores, ~y_test, -test_scores)

    assert first.test.threshold == shuffled.test.threshold == first.val.threshold


# ---------------------------------------------------------------- bootstrap


def test_bootstrap_interval_contains_the_estimate_and_is_reproducible() -> None:
    point = OperatingPoint.at(
        np.array([True] * 200 + [False] * 9_800),
        np.array([1.0] * 150 + [0.0] * 50 + [1.0] * 40 + [0.0] * 9_760),
        threshold=0.5,
    )

    low, high = bootstrap_f1(point)

    assert low < point.f1 < high
    assert high - low < 0.15
    assert bootstrap_f1(point) == (low, high)


def test_bootstrap_of_a_perfect_model_is_a_point() -> None:
    y = np.array([True, False] * 50)
    point = OperatingPoint.at(y, y.astype(float), threshold=0.5)

    assert bootstrap_f1(point) == (1.0, 1.0)


def test_bootstrap_leaves_out_draws_without_an_f1() -> None:
    # 1 caught anomaly + 1 normal: some draws hold only the normal session (F1 = 0 / 0).
    point = OperatingPoint.at(np.array([True, False]), np.array([1.0, 0.0]), threshold=0.5)

    assert bootstrap_f1(point) == (1.0, 1.0)  # every draw that has an F1 is perfect


# ---------------------------------------------------------------- default rule


def test_the_models_own_rule_is_reported_next_to_the_tuned_threshold() -> None:
    y = np.array([False, False, True, True])
    scores = np.array([0.1, 0.4, 0.35, 0.8])
    model = {"model": "m", "default_threshold": 0.5, "default_rule": "half"}

    report = evaluate_model(model, y, scores, y, scores)

    assert report.default_rule == "half"
    assert report.default_test is not None
    assert (report.default_test.tp, report.default_test.fp) == (1, 0)
    assert evaluate_model({"model": "m"}, y, scores, y, scores).default_test is None


# ---------------------------------------------------------------- files


def test_evaluate_hdfs_writes_metrics_figures_and_benchmark(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    n = 400
    split = ["val"] * 200 + ["test"] * 200
    is_anomaly = rng.random(n) < 0.1
    pl.DataFrame(
        {
            "session_id": [f"blk_{i}" for i in range(n)],
            "split": split,
            "is_anomaly": is_anomaly,
            "score_good": is_anomaly + rng.normal(scale=0.3, size=n),
            "score_random": rng.normal(size=n),
        }
    ).write_parquet(tmp_path / "scores.parquet")
    summary = [
        {"model": "good", "title": "Good model", "supervised": False},
        {"model": "random", "title": "Random model", "supervised": True},
    ]
    (tmp_path / "train_summary.json").write_text(json.dumps(summary))
    figure = tmp_path / "docs" / "img" / "pr.png"
    benchmark = tmp_path / "docs" / "benchmark.md"

    reports = evaluate_hdfs(
        [tmp_path / "scores.parquet"],
        [tmp_path / "train_summary.json"],
        tmp_path / "reports",
        benchmark,
        figure,
    )

    assert [r.model for r in reports] == ["good", "random"]
    assert reports[0].test.f1 > reports[1].test.f1
    evaluation = json.loads((tmp_path / "reports" / "evaluation.json").read_text())
    assert evaluation["splits"]["test"]["sessions"] == 200
    assert evaluation["models"][0]["test"]["threshold"] == reports[0].val.threshold
    metrics = json.loads((tmp_path / "reports" / "metrics.json").read_text())  # for DVC
    assert set(metrics) == {"good", "random"}
    assert set(metrics["good"]) == {"val", "test"}
    assert set(metrics["good"]["test"]) == {"average_precision", "precision", "recall", "f1"}
    assert metrics["good"]["test"]["f1"] == round(reports[0].test.f1, 4)
    for png in (figure, figure.with_name("pr-dark.png")):
        assert png.read_bytes().startswith(PNG_SIGNATURE)
    page = benchmark.read_text(encoding="utf-8")
    assert "| Good model |" in page
    assert 'srcset="img/pr-dark.png"' in page
    assert 'src="img/pr.png"' in page
    assert "never deployed" in page  # a supervised model is in the list


def test_benchmark_page_has_no_trailing_spaces_and_ends_with_one_newline() -> None:
    y = np.array([False, True, False, True])
    scores = np.array([0.1, 0.9, 0.2, 0.8])
    report = evaluate_model({"model": "m", "title": "M"}, y, scores, y, scores)

    page = render_benchmark(
        [report], {"val": SplitSize(4, 2), "test": SplitSize(4, 2)}, "a.png", "b.png"
    )

    assert page.endswith("\n")
    assert not page.endswith("\n\n")
    assert all(line == line.rstrip() for line in page.splitlines())
    assert "never deployed" not in page  # no supervised model in the list


# ---------------------------------------------------------------- several training stages


def _stage_scores(path: Path, column: str, ids: list[str], labels: list[bool]) -> Path:
    pl.DataFrame(
        {
            "session_id": ids,
            "split": ["val", "test"] * (len(ids) // 2),
            "is_anomaly": labels,
            column: np.arange(len(ids), dtype=np.float64),
        }
    ).write_parquet(path)
    return path


def test_score_files_of_two_stages_join_on_the_session(tmp_path: Path) -> None:
    labels = [True, False, False, True]
    first = _stage_scores(
        tmp_path / "a.parquet", "score_a", ["blk_1", "blk_2", "blk_3", "blk_4"], labels
    )
    # Same sessions in another order: the join must follow the session, not the row.
    second = pl.read_parquet(first).rename({"score_a": "score_b"}).reverse()
    second.with_columns(pl.col("score_b") * 10).write_parquet(tmp_path / "b.parquet")

    merged = load_scores([first, tmp_path / "b.parquet"])

    assert merged.columns == ["session_id", "split", "is_anomaly", "score_a", "score_b"]
    assert merged["session_id"].to_list() == ["blk_1", "blk_2", "blk_3", "blk_4"]
    assert merged["score_b"].to_list() == [0.0, 10.0, 20.0, 30.0]


def test_score_files_with_different_sessions_are_refused(tmp_path: Path) -> None:
    labels = [True, True, False, False]  # reversed, the labels differ
    first = _stage_scores(
        tmp_path / "a.parquet", "score_a", ["blk_1", "blk_2", "blk_3", "blk_4"], labels
    )
    other = _stage_scores(
        tmp_path / "b.parquet", "score_b", ["blk_1", "blk_2", "blk_3", "blk_9"], labels
    )
    relabelled = _stage_scores(
        tmp_path / "c.parquet", "score_c", ["blk_1", "blk_2", "blk_3", "blk_4"], labels[::-1]
    )

    for path in (other, relabelled):
        with pytest.raises(ValueError, match="different sessions"):
            load_scores([first, path])


def test_the_same_model_in_two_score_files_is_refused(tmp_path: Path) -> None:
    ids, labels = ["blk_1", "blk_2"], [True, False]
    first = _stage_scores(tmp_path / "a.parquet", "score_a", ids, labels)
    again = _stage_scores(tmp_path / "b.parquet", "score_a", ids, labels)

    with pytest.raises(ValueError, match="score_a"):
        load_scores([first, again])


def test_summaries_put_the_supervised_reference_last(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text(
        json.dumps([{"model": "pca"}, {"model": "ref", "supervised": True}, {"model": "if"}])
    )
    (tmp_path / "b.json").write_text(json.dumps([{"model": "deeplog", "supervised": False}]))

    models = load_summaries([tmp_path / "a.json", tmp_path / "b.json"])

    assert [m["model"] for m in models] == ["pca", "if", "deeplog", "ref"]


def test_a_model_trained_by_two_stages_is_refused(tmp_path: Path) -> None:
    for name in ("a.json", "b.json"):
        (tmp_path / name).write_text(json.dumps([{"model": "pca"}]))

    with pytest.raises(ValueError, match="pca"):
        load_summaries([tmp_path / "a.json", tmp_path / "b.json"])


def test_a_model_keeps_its_colour_whatever_else_is_plotted() -> None:
    assert series_slots(["pca", "iforest", "deeplog", "logreg_reference"]) == {
        "pca": 0,
        "iforest": 1,
        "deeplog": 3,
        "logreg_reference": 2,
    }
    assert series_slots(["deeplog"]) == {"deeplog": 3}
    # Unknown models take the lowest free slots, in order.
    assert series_slots(["new", "pca", "other"]) == {"new": 1, "pca": 0, "other": 2}


# ---------------------------------------------------------------- cost table (task 2.6)

LATENCY = {
    "timings": [
        {"model": "pca", "runtime": "scikit-learn", "case": "one session", "p50_ms": 0.2,
         "p95_ms": 0.4},
        {"model": "pca", "runtime": "ONNX Runtime", "case": "one session", "p50_ms": 0.02,
         "p95_ms": 0.03},
        {"model": "pca", "runtime": "ONNX Runtime", "case": "batch of 1,024 sessions",
         "p50_ms": 0.3, "p95_ms": 0.6},
        {"model": "iforest", "runtime": "scikit-learn", "case": "one session", "p50_ms": 5.0,
         "p95_ms": 6.0},
        {"model": "deeplog", "runtime": "ONNX Runtime", "case": "one session (20 windows)",
         "p50_ms": 0.47, "p95_ms": 0.79},
    ],
    "sizes_bytes": {
        "pca.joblib": 7917, "pca.onnx": 5070, "iforest.joblib": 3_587_229,
        "deeplog.pt": 227_970, "deeplog.onnx": 234_029,
    },
}  # fmt: skip
MODELS: list[dict[str, Any]] = [
    {"model": "pca", "fit_seconds": 1.34},
    {"model": "iforest", "fit_seconds": 9.22},
    {"model": "deeplog", "fit_seconds": 66.66},
    {"model": "logbert"},
]


def test_costs_prefer_onnx_runtime_and_the_onnx_file() -> None:
    costs = {c.model: c for c in model_costs(MODELS, LATENCY)}

    assert (costs["pca"].served_with, costs["pca"].session_p50_ms) == ("ONNX Runtime", 0.02)
    assert costs["pca"].size_bytes == 5070  # the ONNX file, not pca.joblib
    assert (costs["iforest"].served_with, costs["iforest"].size_bytes) == (
        "scikit-learn",
        3_587_229,
    )
    assert costs["deeplog"].session_p95_ms == 0.79  # "one session (20 windows)" counts
    assert costs["deeplog"].fit_seconds == 66.66
    assert costs["logbert"] == Cost("logbert", "CPU", None, None, None, None, None)


def test_an_imported_model_shows_where_it_was_trained(tmp_path: Path) -> None:
    imported = tmp_path / "hdfs_v1_logbert"
    imported.mkdir()
    record = {"model": "logbert", "environment": {"device": "cuda", "gpu": "Tesla T4"}}
    (imported / "import.json").write_text(json.dumps(record), encoding="utf-8")

    assert trained_on("logbert", [tmp_path / "hdfs_v1", imported]) == "GPU (Tesla T4)"
    assert trained_on("pca", [imported]) == "CPU"


def test_the_page_shows_the_cost_table_only_with_timings(tmp_path: Path) -> None:
    y = np.array([False, True, False, True])
    scores = np.array([0.1, 0.9, 0.2, 0.8])
    report = evaluate_model({"model": "pca", "title": "PCA residual"}, y, scores, y, scores)
    sizes = {"val": SplitSize(4, 2), "test": SplitSize(4, 2)}
    costs = model_costs([{"model": "pca", "fit_seconds": 1.34}], LATENCY)

    page = render_benchmark([report], sizes, "a.png", "b.png", costs=costs)

    assert "| PCA residual | CPU | 1.34 s | ONNX Runtime | 5.07 kB | 0.02 / 0.03 |" in page
    assert "## Cost" not in render_benchmark([report], sizes, "a.png", "b.png")
    assert load_latency(tmp_path / "missing.json") is None


def test_missing_numbers_say_so() -> None:
    y = np.array([False, True, False, True])
    report = evaluate_model({"model": "x", "title": "X"}, y, y * 1.0, y, y * 1.0)
    cost = Cost("x", "CPU", None, None, None, None, None)

    page = render_benchmark(
        [report], {"val": SplitSize(4, 2), "test": SplitSize(4, 2)}, "a", "b", costs=[cost]
    )

    assert "| X | CPU | not recorded | not measured | not measured | not measured |" in page
