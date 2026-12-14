"""Training on Kaggle (or Colab): the file to upload, where the notebook runs, the output.

The GPU notebook (``ml/notebooks/kaggle_logbert.ipynb``) needs the parsed sessions.
``bundle_sessions`` writes them to one Parquet file for the user to upload as a
private Kaggle Dataset (ADR 0012). It holds labels for train and validation only:
the test sessions go up unlabelled, so nothing on Kaggle can measure on them, and
the test split is still used once, on the laptop (ADR 0005).
"""

from __future__ import annotations

import hashlib
import logging
import os
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import polars as pl

log = logging.getLogger(__name__)

SESSIONS_FILE = "hdfs_v1_sessions.parquet"
COLUMNS = ("session_id", "split", "template_ids", "is_anomaly")
OUTPUT_ZIP = "logbert_output.zip"
#: The notebook's outputs, in the order they go into the zip.
OUTPUT_FILES = (
    "metrics.json",
    "train_summary.json",
    "logbert.json",
    "logbert.pt",
    "logbert.onnx",
    "scores_logbert.parquet",
)


def bundle_sessions(sessions_path: Path, out_path: Path) -> dict[str, Any]:
    """``sessions.parquet`` -> the upload file: four columns, test labels removed."""
    sessions = pl.read_parquet(sessions_path, columns=list(COLUMNS))
    bundle = sessions.with_columns(
        pl.when(pl.col("split") == "test")
        .then(None)
        .otherwise(pl.col("is_anomaly"))
        .alias("is_anomaly")
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bundle.write_parquet(out_path, compression="zstd")
    labelled = bundle.group_by("split").agg(pl.col("is_anomaly").is_not_null().sum()).sort("split")
    return {
        "path": out_path.as_posix(),
        "sessions": bundle.height,
        "labelled": {str(s): int(n) for s, n in labelled.iter_rows()},
        "bytes": out_path.stat().st_size,
        "sha256": hashlib.sha256(out_path.read_bytes()).hexdigest(),
    }


# ---------------------------------------------------------------- where the notebook runs


@dataclass(frozen=True)
class Place:
    """Where the notebook runs: where to look for the sessions file, where to write."""

    name: str  # "kaggle", "colab" or "local"
    search: tuple[Path, ...]
    output: Path
    recursive: bool = False  # look in sub-folders too (Kaggle: one per attached dataset)


def where(env: Mapping[str, str] | None = None, cwd: Path | None = None) -> Place:
    """Kaggle and Colab announce themselves in environment variables.

    ``LOGAD_SESSIONS`` (a file) and ``LOGAD_OUTPUT`` (a folder) override the paths
    anywhere; the tests use them.
    """
    env = os.environ if env is None else env
    cwd = Path.cwd() if cwd is None else cwd
    if "KAGGLE_KERNEL_RUN_TYPE" in env:
        place = Place("kaggle", (Path("/kaggle/input"),), Path("/kaggle/working/logbert"), True)
    elif "COLAB_RELEASE_TAG" in env or "COLAB_GPU" in env:  # uploaded, or on a mounted Drive
        search = (Path("/content"), Path("/content/drive/MyDrive"))
        place = Place("colab", search, Path("/content/logbert"))
    else:  # this repo: the notebook runs in ml/notebooks
        ml = cwd.parent if cwd.name == "notebooks" else cwd
        place = Place("local", (ml / "data" / "kaggle",), ml / "data" / "kaggle" / "output")
    if "LOGAD_SESSIONS" in env:
        place = replace(place, search=(Path(env["LOGAD_SESSIONS"]),))
    if "LOGAD_OUTPUT" in env:
        place = replace(place, output=Path(env["LOGAD_OUTPUT"]))
    return place


def find_sessions(place: Place) -> Path:
    """The sessions file: given directly, or the first one found in the search folders."""
    found: list[Path] = []
    for root in place.search:
        if root.is_file():
            found.append(root)
        elif place.recursive and root.is_dir():
            found += sorted(root.rglob(SESSIONS_FILE))
        elif (root / SESSIONS_FILE).is_file():
            found.append(root / SESSIONS_FILE)
    if not found:
        raise FileNotFoundError(
            f"no {SESSIONS_FILE} under {[p.as_posix() for p in place.search]}: on Kaggle, add "
            "the private dataset with 'Add Input'; locally, run `task ml:kaggle-bundle`"
        )
    if len(found) > 1:
        log.warning("several %s files; using %s", SESSIONS_FILE, found[0])
    return found[0]


def zip_output(out_dir: Path, zip_path: Path) -> Path:
    """The notebook's outputs in one zip, to download with one click."""
    missing = [name for name in OUTPUT_FILES if not (out_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(f"{out_dir} lacks {missing}")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in OUTPUT_FILES:
            archive.write(out_dir / name, arcname=name)
    return zip_path
