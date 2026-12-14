"""Tests for the text writers: same bytes on every OS."""

from __future__ import annotations

import json
from pathlib import Path

from logad.files import write_json, write_text


def test_write_text_uses_lf_and_utf8(tmp_path: Path) -> None:
    path = tmp_path / "page.md"
    write_text(path, "# Résumé\n\nline two\n")
    assert path.read_bytes() == "# Résumé\n\nline two\n".encode()  # no \r, even on Windows


def test_write_json_is_indented_with_a_final_newline(tmp_path: Path) -> None:
    path = tmp_path / "metrics.json"
    write_json(path, {"pca": {"f1": 0.9794}})
    raw = path.read_bytes()
    assert b"\r" not in raw
    assert raw.endswith(b"}\n")
    assert json.loads(raw) == {"pca": {"f1": 0.9794}}
