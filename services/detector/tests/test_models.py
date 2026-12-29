"""Loading the shop's two models from folders logad wrote, and refusing broken ones."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from detector.models import ModelError, Models, TraceModel, WindowModel, sha256
from detector_testing import Trained
from logad import shop_windows as sw
from logad.runtime import PCARuntime

SERVICES = ["shop-orders", "shop-payments", "shop-storefront"]


def manifest_of(folder: Path, name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((folder / name).read_text(encoding="utf-8"))
    return loaded


def changed(folder: Path, into: Path, name: str, change: Callable[[dict[str, Any]], None]) -> Path:
    """A copy of a model folder whose manifest `name` went through `change`."""
    shutil.copytree(folder, into)
    manifest = manifest_of(into, name)
    change(manifest)
    (into / name).write_text(json.dumps(manifest), encoding="utf-8")
    return into


# ---------------------------------------------------------------- the window model


def test_the_window_model_loads_every_service_as_logad_wrote_it(trained: Trained) -> None:
    manifest = manifest_of(trained.windows, "windows.json")

    model = WindowModel.load(trained.windows)

    assert model.window == timedelta(minutes=1)
    assert list(model.services) == SERVICES
    for service, loaded in model.services.items():
        entry = manifest["services"][service]
        assert list(loaded.features) == entry["features"]
        assert list(loaded.keys) == sw.keys_of(entry["features"])
        assert loaded.threshold == entry["threshold"]
        assert loaded.normal is not None
        assert loaded.normal.lines == entry["normal"]["lines"]
        assert list(loaded.normal.score_edges) == entry["normal"]["scores"]["edges"]
        assert list(loaded.normal.score_minutes) == entry["normal"]["scores"]["minutes"]


def test_its_scores_are_the_ones_logad_checked(trained: Trained) -> None:
    """logad's export compared ONNX Runtime with scikit-learn on these windows."""
    model = WindowModel.load(trained.windows)
    windows = pl.read_parquet(trained.baseline / "windows.parquet")

    for service, loaded in model.services.items():
        x = sw.feature_matrix(windows.filter(pl.col("service") == service), loaded.keys)
        expected = PCARuntime(trained.windows / f"{service}.onnx").score_counts(x)

        np.testing.assert_array_equal(loaded.scores(x), expected)
        assert loaded.scores(x[0]).shape == (1,)  # one row at a time too


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda m: m.update(model="iforest"), "model 'iforest', not 'pca'"),
        (lambda m: m.update(services={}), "no services"),
        (lambda m: m["services"]["shop-orders"].update(sha256="0" * 64), "sha256"),
        (lambda m: m["services"]["shop-orders"].update(file="nowhere.onnx"), "missing"),
        (lambda m: m.update(window_s=30), "made for 60 s windows"),
        (
            lambda m: m["services"]["shop-orders"]["features"].reverse(),
            "not in the order the detector builds",
        ),
        (
            lambda m: m["services"]["shop-orders"]["features"].pop(0),
            "its features differ from windows.json's",
        ),
        (
            lambda m: m["services"].update({"shop-orders": m["services"]["shop-payments"]}),
            "made for 'shop-payments', not 'shop-orders'",
        ),
    ],
)
def test_a_window_model_that_does_not_match_its_files_is_refused(
    trained: Trained, tmp_path: Path, change: Callable[[dict[str, Any]], None], error: str
) -> None:
    folder = changed(trained.windows, tmp_path / "model", "windows.json", change)

    with pytest.raises(ModelError, match=error):
        WindowModel.load(folder)


def test_a_version_from_before_drift_was_measured_still_loads(
    trained: Trained, tmp_path: Path
) -> None:
    """Going back to it must stay possible."""
    folder = changed(trained.windows, tmp_path / "model", "windows.json", without_normal)

    loaded = WindowModel.load(folder)

    assert [model.normal for model in loaded.services.values()] == [None, None, None]


def without_normal(manifest: dict[str, Any]) -> None:
    for entry in manifest["services"].values():
        del entry["normal"]


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda n: n["lines"].popitem(), "lines are not those of its keys"),
        (lambda n: n["lines"].update(more=1), "lines are not those of its keys"),
        (
            lambda n: n["lines"].update(dict.fromkeys(n["lines"], 0)),
            "lines are not those of its keys",
        ),
        (lambda n: n["scores"]["edges"].reverse(), "scores do not add up"),
        (lambda n: n["scores"]["edges"].pop(), "scores do not add up"),
        (lambda n: n["scores"]["minutes"].append(1), "scores do not add up"),
        (lambda n: n["scores"].update(minutes=[0] * 10), "scores do not add up"),
        (lambda n: n["scores"].update(minutes=[-1] + [5] * 9), "scores do not add up"),
    ],
)
def test_a_normal_that_does_not_add_up_is_refused(
    trained: Trained, tmp_path: Path, change: Callable[[dict[str, Any]], None], error: str
) -> None:
    """Better than a drift that is none, or a start that fails an hour later."""

    def of_one(manifest: dict[str, Any]) -> None:
        change(manifest["services"]["shop-orders"]["normal"])

    folder = changed(trained.windows, tmp_path / "model", "windows.json", of_one)

    with pytest.raises(ModelError, match=f"shop-orders: its normal {error}"):
        WindowModel.load(folder)


def test_a_changed_onnx_file_is_refused(trained: Trained, tmp_path: Path) -> None:
    folder = tmp_path / "model"
    shutil.copytree(trained.windows, folder)
    path = folder / "shop-orders.onnx"
    path.write_bytes(path.read_bytes() + b"\0")

    with pytest.raises(ModelError, match="sha256"):
        WindowModel.load(folder)


def test_a_folder_without_a_manifest_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ModelError, match=r"windows\.json: missing"):
        WindowModel.load(tmp_path)
    with pytest.raises(ModelError, match=r"traces\.json: missing"):
        TraceModel.load(tmp_path)


def test_sha256_reads_the_whole_file(tmp_path: Path) -> None:
    path = tmp_path / "big"
    path.write_bytes(b"x" * (3 << 20))  # more than one block

    assert sha256(path) == hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- the trace model


def longest(manifest: dict[str, Any]) -> dict[str, Any]:
    pattern: dict[str, Any] = max(manifest["patterns"], key=lambda p: len(p["keys"]))
    return pattern


def test_the_trace_model_knows_every_pattern_logad_wrote(trained: Trained) -> None:
    manifest = manifest_of(trained.traces, "traces.json")

    model = TraceModel.load(trained.traces)

    assert model.keys == frozenset(manifest["keys"])
    for pattern in manifest["patterns"]:
        verdict = model.check(list(reversed(pattern["keys"])))  # any order
        assert not verdict.alert
        assert verdict.pattern == tuple(pattern["keys"])
        assert verdict.new_keys == ()


def test_a_trace_alerts_when_its_pattern_is_unknown(trained: Trained) -> None:
    model = TraceModel.load(trained.traces)
    known = sorted(model.patterns, key=len)[-1]  # a checkout, the longest
    new = "shop-orders | error | database error"

    more = model.check([*known, known[0]])  # one more of a known line
    other = model.check([new, *known, new])

    assert more.alert
    assert more.new_keys == ()
    assert other.alert
    assert other.new_keys == (new,)  # once, though written twice
    assert model.check([]).alert  # no known pattern is empty


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda m: m.update(model="logbert"), "model 'logbert', not 'lookup'"),
        (lambda m: longest(m)["keys"].reverse(), "not sorted"),
        (lambda m: m["keys"].append("shop-x | info | never"), "not the keys of its patterns"),
        (lambda m: m["keys"].pop(), "not the keys of its patterns"),
    ],
)
def test_a_trace_model_that_does_not_add_up_is_refused(
    trained: Trained, tmp_path: Path, change: Callable[[dict[str, Any]], None], error: str
) -> None:
    folder = changed(trained.traces, tmp_path / "model", "traces.json", change)

    with pytest.raises(ModelError, match=error):
        TraceModel.load(folder)


def test_both_load_together_with_their_versions(trained: Trained) -> None:
    models = Models.load(trained.traces, trained.windows, trace_version=3, window_version=7)

    assert (models.trace_version, models.window_version) == (3, 7)
    assert list(models.windows.services) == SERVICES
    assert Models.load(trained.traces, trained.windows).trace_version is None


# What is set when Python looks for ONNX Runtime, in a process of its own.
AT_LOADING = """
import os, sys
class Watch:
    def find_spec(self, name, path=None, target=None):
        if name == "onnxruntime":
            print(os.environ.get("ORT_DISABLE_TELEMETRY"))
sys.meta_path.insert(0, Watch())
import detector.models
"""


def test_onnx_runtime_does_not_report_its_usage() -> None:
    """It would tell Microsoft, unless this is set before it is loaded (ADR 0006)."""
    clean = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    ran = subprocess.run(  # noqa: S603 (this Python; the code above)
        [sys.executable, "-c", AT_LOADING], env=clean, capture_output=True, text=True, check=True
    )
    assert ran.stdout.split() == ["1"]
