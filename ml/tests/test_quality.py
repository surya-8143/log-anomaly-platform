"""The quality gate and the weekly benchmark (ADR 0083)."""

from __future__ import annotations

import copy
import json
import lzma
from pathlib import Path
from typing import Any

import pytest
import yaml

from logad import quality
from logad.cli import main

ML = Path(__file__).parent.parent
SAMPLE = Path(__file__).parent / "fixtures" / "quality"
RECORDED: dict[str, Any] = json.loads(
    (ML / "reports" / "quality" / "metrics.json").read_text(encoding="utf-8")
)


def changed(*path: str, by: float) -> dict[str, Any]:
    """The recorded results, with the number at `path` moved by `by`."""
    results = copy.deepcopy(RECORDED)
    place = results
    for key in path[:-1]:
        place = place[key]
    place[path[-1]] += by
    return results


def failed(now: dict[str, Any]) -> list[tuple[str, str]]:
    return [(c.what, c.verdict) for c in quality.gate_checks(RECORDED, now) if not c.passed]


def test_the_recorded_results_pass() -> None:
    assert failed(RECORDED) == []


@pytest.mark.parametrize("model", ["pca", "iforest", "deeplog", "logreg_reference"])
def test_an_f1_may_fall_by_the_tolerance_and_no_more(model: str) -> None:
    path = ("hdfs", "models", model, "f1")
    assert failed(changed(*path, by=-quality.SAMPLE_TOLERANCE)) == []
    worse = changed(*path, by=-quality.SAMPLE_TOLERANCE - 0.001)
    assert failed(worse) == [(f"F1, {model}", "WORSE")]
    assert failed(changed(*path, by=0.01)) == []


@pytest.mark.parametrize("by", [-1, 1])
def test_the_number_of_templates_must_be_the_same(by: int) -> None:
    now = changed("hdfs", "templates", by=by)
    assert failed(now) == [("templates in the HDFS sample", "CHANGED")]


def test_the_shops_model_must_catch_as_many_faults_with_no_more_alarms() -> None:
    assert failed(changed("shop", "faults_caught", by=-1)) == [
        ("shop: faults caught, of 12", "WORSE")
    ]
    assert failed(changed("shop", "alarms_outside_faults", by=1)) == [
        ("shop: alarms outside faults", "WORSE")
    ]
    assert failed(changed("shop", "faults_caught", by=1)) == []
    assert failed(changed("shop", "alarms_outside_faults", by=-1)) == []


def test_a_model_that_is_gone_does_not_pass() -> None:
    now = copy.deepcopy(RECORDED)
    del now["hdfs"]["models"]["deeplog"]
    assert failed(now) == [("F1, deeplog", "NOT MEASURED")]


def test_the_table_says_what_got_worse() -> None:
    checks = quality.gate_checks(RECORDED, changed("shop", "faults_caught", by=-3))
    lines = quality.table("Models", checks, ["A note."]).splitlines()
    assert "| shop: faults caught, of 12 | 11 | 8 | at least 11 | WORSE |" in lines
    assert "| F1, pca | 0.984 | 0.984 | at least 0.934 | ok |" in lines
    assert lines[0] == "### Models"
    assert lines[-1] == "A note."


@pytest.fixture
def quick_params(tmp_path: Path) -> Path:
    """params.yaml, with less training: these tests are about the gate, not the models."""
    params = yaml.safe_load((ML / "params.yaml").read_text(encoding="utf-8"))
    params["models"]["iforest"]["n_estimators"] = 10
    params["deeplog"]["epochs"] = 1
    params["shop_windows"]["iforest_trees"] = 10
    path = tmp_path / "params.yaml"
    path.write_text(yaml.safe_dump(params), encoding="utf-8")
    return path


def test_the_gate_trains_on_the_sample_and_catches_a_worse_model(
    tmp_path: Path, quick_params: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One epoch is too little for DeepLog: against the results of a whole training, the
    gate must fail, for that alone. Every other model is as recorded."""
    summary = tmp_path / "summary.md"
    summary.write_text("before\n", encoding="utf-8")
    recorded = tmp_path / "recorded.json"
    results = copy.deepcopy(RECORDED)
    del results["hdfs"]["models"]["iforest"]  # quick_params gives it fewer trees
    recorded.write_text(json.dumps(results), encoding="utf-8")
    code = main(
        [
            "gate",
            *("--sample", str(SAMPLE)),
            *("--recorded", str(recorded)),
            *("--work-dir", str(tmp_path / "work")),
            *("--params", str(quick_params)),
            *("--summary", str(summary)),
        ]
    )
    table = summary.read_text(encoding="utf-8")
    assert code == 1
    assert table.startswith("before\n### Models on the sample\n")
    assert table.removeprefix("before\n") in capsys.readouterr().out
    assert [line.split("|")[1].strip() for line in table.splitlines() if "WORSE" in line] == [
        "F1, deeplog"
    ]
    assert table.count("| ok |") == 5
    assert "task ml:gate -- --record" in table


def fake_run(models: dict[str, Any]) -> Any:
    def run(log_path: Path, labels_path: Path, work: Path, params: Any) -> dict[str, Any]:
        assert log_path.name == "HDFS.log"
        assert labels_path.name == "anomaly_label.csv"
        return {"templates": 53, "models": models}

    return run


def test_recording_replaces_the_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quality, "run_hdfs", fake_run({"pca": {"f1": 0.5}}))
    shop = {"faults": 12, "faults_caught": 3, "alarms_outside_faults": 0}
    monkeypatch.setattr(quality, "run_shop", lambda *_: shop)
    recorded = tmp_path / "new" / "metrics.json"
    passed, table = quality.gate(SAMPLE, recorded, tmp_path / "work", {}, record=True)
    assert passed
    assert "| F1, pca | 0.500 | 0.500 | at least 0.450 | ok |" in table
    assert json.loads(recorded.read_text(encoding="utf-8"))["shop"] == shop
    # The log is unpacked as it was cut.
    packed = lzma.decompress((SAMPLE / "hdfs" / "HDFS.log.xz").read_bytes())
    assert (tmp_path / "work" / "HDFS.log").read_bytes() == packed


@pytest.mark.parametrize(("fall", "code"), [(0.02, 0), (0.021, 1)])
def test_the_benchmark_compares_with_the_published_results(
    fall: float,
    code: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    published_path = ML / "reports" / "hdfs_v1" / "metrics.json"
    published = json.loads(published_path.read_text(encoding="utf-8"))
    now = {m: dict(splits["test"]) for m, splits in published.items() if m != "logbert"}
    now["pca"]["f1"] = round(now["pca"]["f1"] - fall, 4)
    monkeypatch.setattr(quality, "run_hdfs", fake_run(now))
    arguments = ["--published", str(published_path), "--work-dir", str(tmp_path)]
    assert main(["benchmark", *arguments, "--params", str(ML / "params.yaml")]) == code
    table = capsys.readouterr().out
    assert table.count("| ok |") == 4 - code
    assert "logbert |" not in table  # trained on Kaggle: the notes say so
    assert "LogBERT-lite is trained on Kaggle" in table
