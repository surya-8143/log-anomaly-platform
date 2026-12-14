"""Read the pipeline settings file, params.yaml (the one DVC tracks)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def load_params(path: Path | None) -> dict[str, Any]:
    """The settings as a dict; an empty dict when no file is given."""
    if path is None:
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping at the top level, got {type(data).__name__}")
    return data
