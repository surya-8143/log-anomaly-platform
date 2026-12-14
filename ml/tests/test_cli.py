"""Tests for the ``logad`` command line itself (each command is tested with its module)."""

from __future__ import annotations

import io
import sys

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
