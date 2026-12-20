"""Tests for params.yaml: reading it, and keeping it in step with the code defaults."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import pytest

from log_templates import DrainSettings
from logad.models import MODELS
from logad.params import load_params
from logad.sessionize import SplitFractions

PARAMS_FILE = Path(__file__).resolve().parents[1] / "params.yaml"


def test_no_file_means_no_settings() -> None:
    assert load_params(None) == {}


def test_reads_nested_settings(tmp_path: Path) -> None:
    path = tmp_path / "params.yaml"
    path.write_text("models:\n  pca:\n    variance: 0.9\n", encoding="utf-8")

    assert load_params(path) == {"models": {"pca": {"variance": 0.9}}}


def test_an_empty_file_is_no_settings(tmp_path: Path) -> None:
    path = tmp_path / "params.yaml"
    path.write_text("# nothing yet\n", encoding="utf-8")

    assert load_params(path) == {}


def test_a_list_at_the_top_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "params.yaml"
    path.write_text("- 1\n- 2\n", encoding="utf-8")

    with pytest.raises(ValueError, match="mapping"):
        load_params(path)


# The pipeline's params.yaml says its values match the code defaults, so that the
# published results come out the same with or without it. These tests keep that true.


def test_pipeline_parse_settings_match_the_code_defaults() -> None:
    parse = load_params(PARAMS_FILE)["parse"]
    defaults = DrainSettings()

    assert parse == {"sim_th": defaults.sim_th, "depth": defaults.depth}


def test_pipeline_split_matches_the_code_defaults() -> None:
    split = load_params(PARAMS_FILE)["split"]
    defaults = SplitFractions()

    assert split == {"train": defaults.train, "val": defaults.val}


def test_pipeline_model_settings_match_the_code_defaults() -> None:
    models = load_params(PARAMS_FILE)["models"]

    assert set(models) == set(MODELS)
    for name, cls in MODELS.items():
        assert models[name] == cls().params(), name


def test_pipeline_deeplog_settings_match_the_code_defaults() -> None:
    pytest.importorskip("torch")
    from logad.deeplog import DeepLogSettings

    assert load_params(PARAMS_FILE)["deeplog"] == asdict(DeepLogSettings())


def test_pipeline_shop_window_settings_match_the_code_defaults() -> None:
    from logad.shop_windows import WindowSettings

    assert load_params(PARAMS_FILE)["shop_windows"] == asdict(WindowSettings())


def test_pipeline_shop_trace_settings_match_the_code_defaults() -> None:
    from logad.shop_traces import TraceSettings

    assert load_params(PARAMS_FILE)["shop_traces"] == asdict(TraceSettings())
