"""Tests for the ``logad`` command line itself (each command is tested with its module)."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

from logad import cli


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
    assert len(args.model_dir) == 2


def test_evaluate_inputs_given_on_the_command_line_replace_the_defaults() -> None:
    args = cli._build_parser().parse_args(
        ["evaluate", "--scores", "a.parquet", "--scores", "b.parquet", "--summary", "a.json"]
    )

    cli._default_stage_outputs(args)

    assert args.scores == [Path("a.parquet"), Path("b.parquet")]
    assert args.summary == [Path("a.json")]
    assert args.model_dir == cli.STAGE_OUTPUTS["model_dir"]  # not given: every stage's
