"""Tests for the ``logad`` command line itself (each command is tested with its module)."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest
import yaml

from logad import cli

ML = Path(__file__).parents[1]


@pytest.mark.parametrize("name", ["stdout", "stderr"])
def test_output_survives_characters_outside_the_windows_code_page(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # Under DVC on Windows, output goes to a pipe in cp1252; MLflow then prints an emoji.
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", newline="\n")
    monkeypatch.setattr(sys, name, stream)

    cli._use_utf8_output()
    stream.write("\N{RUNNER} View run pca\n")
    stream.flush()

    assert raw.getvalue().decode("utf-8") == "\N{RUNNER} View run pca\n"


def test_cp1252_alone_would_crash() -> None:
    # The failure the fix above prevents.
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    with pytest.raises(UnicodeEncodeError):
        stream.write("\N{RUNNER}")


def test_evaluate_reads_every_training_stage_by_default() -> None:
    args = cli._build_parser().parse_args(["evaluate"])

    cli._default_stage_outputs(args)

    assert args.scores == cli.STAGE_OUTPUTS["scores"]
    assert args.summary == cli.STAGE_OUTPUTS["summary"]
    assert len(args.model_dir) == 3  # train, train_deep, import_logbert


def test_evaluate_inputs_given_on_the_command_line_replace_the_defaults() -> None:
    args = cli._build_parser().parse_args(
        ["evaluate", "--scores", "a.parquet", "--scores", "b.parquet", "--summary", "a.json"]
    )

    cli._default_stage_outputs(args)

    assert args.scores == [Path("a.parquet"), Path("b.parquet")]
    assert args.summary == [Path("a.json")]
    assert args.model_dir == cli.STAGE_OUTPUTS["model_dir"]  # not given: every stage's


def test_dvc_re_evaluates_when_any_models_scores_or_summary_change() -> None:
    """evaluate reads every stage's files by default; DVC must know them as deps too."""
    stages = yaml.safe_load((ML / "dvc.yaml").read_text(encoding="utf-8"))["stages"]
    deps = set(stages["evaluate"]["deps"])
    for path in cli.STAGE_OUTPUTS["scores"] + cli.STAGE_OUTPUTS["summary"]:
        assert path.as_posix() in deps
    outs = [out for stage in stages.values() for out in stage.get("outs", [])]
    made = {
        out if isinstance(out, str) else next(iter(out)) for out in outs
    }  # path, or {path: opts}
    for folder in cli.STAGE_OUTPUTS["model_dir"]:
        assert folder.as_posix() in made  # every model folder comes from a stage
