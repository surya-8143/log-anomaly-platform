"""The notebooks run from top to bottom.

The EDA notebook runs on a pipeline run over the tiny fixture, so CI needs no
dataset; the Kaggle notebook runs locally on a tiny upload file with a tiny model.
The numbers are meaningless at that size; the tests prove every cell still works.
"""

from __future__ import annotations

import ast
import json
import tomllib
import zipfile
from pathlib import Path

import nbformat
import polars as pl
import pytest
from nbclient import NotebookClient

from logad.features import featurize_hdfs
from logad.hdfs import parse_log
from logad.kaggle import OUTPUT_FILES
from logad.schemas import SPLITS
from logad.sessionize import SplitFractions, sessionize_hdfs

ML = Path(__file__).parents[1]
NOTEBOOK = ML / "notebooks" / "01-hdfs-eda.ipynb"
FIXTURE = ML / "tests" / "fixtures" / "hdfs_tiny"


# Windows only: the kernel client warns that its default event loop needs a helper thread.
@pytest.mark.filterwarnings("ignore:Proactor event loop:RuntimeWarning")
def test_eda_notebook_runs_on_the_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    interim = tmp_path / "data" / "interim" / "hdfs_v1"
    processed = tmp_path / "data" / "processed" / "hdfs_v1"
    parse_log(FIXTURE / "HDFS.log", interim)
    sessionize_hdfs(
        interim / "events.parquet",
        FIXTURE / "anomaly_label.csv",
        processed,
        SplitFractions(0.6, 0.2),
    )
    featurize_hdfs(processed / "sessions.parquet", processed)
    monkeypatch.setenv("LOGAD_ML_DIR", str(tmp_path))  # the kernel inherits the environment

    notebook = nbformat.read(NOTEBOOK, as_version=4)
    NotebookClient(
        notebook,
        timeout=120,
        kernel_name="python3",
        resources={"metadata": {"path": str(NOTEBOOK.parent)}},
    ).execute()

    outputs = [o for cell in notebook.cells if cell.cell_type == "code" for o in cell.outputs]
    assert [o for o in outputs if o.output_type == "error"] == []
    assert sum("image/png" in o.get("data", {}) for o in outputs) == 3
    # No scores in a fixture run: the false-alarm cell says how to get them.
    assert any("run `task ml:repro`" in o.get("text", "") for o in outputs)


KAGGLE_NOTEBOOK = ML / "notebooks" / "kaggle_logbert.ipynb"
TINY_LOGBERT = {
    "d_model": 16, "heads": 2, "layers": 1, "ff_dim": 32, "max_len": 16, "epochs": 2,
    "samples_per_epoch": 128, "batch_size": 32, "top_g_grid": [1, 2],
}  # fmt: skip


def _kaggle_bundle(path: Path) -> None:
    """A tiny upload file: normal sessions 1 2 3, anomalies in val, test unlabelled."""
    rows: list[tuple[str, str, list[int], bool | None]] = [
        (f"blk_{i}", "train", [1, 2, 3], False) for i in range(40)
    ]
    rows += [("blk_50", "val", [1, 2, 3], False), ("blk_51", "val", [1, 3], True)]
    rows += [("blk_60", "test", [1, 2, 3], None), ("blk_61", "test", [3, 2], None)]
    pl.DataFrame(
        rows,
        schema={
            "session_id": pl.String,
            "split": SPLITS,
            "template_ids": pl.List(pl.UInt32),
            "is_anomaly": pl.Boolean,
        },
        orient="row",
    ).write_parquet(path)


@pytest.mark.filterwarnings("ignore:Proactor event loop:RuntimeWarning")
def test_the_kaggle_notebook_trains_exports_and_zips_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("torch")
    pytest.importorskip("onnxscript")
    sessions = tmp_path / "hdfs_v1_sessions.parquet"
    _kaggle_bundle(sessions)
    for variable in ("KAGGLE_KERNEL_RUN_TYPE", "COLAB_RELEASE_TAG", "COLAB_GPU"):
        monkeypatch.delenv(variable, raising=False)  # nothing is pip-installed
    monkeypatch.setenv("LOGAD_SESSIONS", str(sessions))
    monkeypatch.setenv("LOGAD_OUTPUT", str(tmp_path / "logbert"))
    monkeypatch.setenv("LOGAD_LOGBERT_SETTINGS", json.dumps(TINY_LOGBERT))

    notebook = nbformat.read(KAGGLE_NOTEBOOK, as_version=4)
    assert all(c.get("outputs", []) == [] for c in notebook.cells)  # committed without outputs
    NotebookClient(
        notebook,
        timeout=300,
        kernel_name="python3",
        resources={"metadata": {"path": str(KAGGLE_NOTEBOOK.parent)}},
    ).execute()

    outputs = [o for cell in notebook.cells if cell.cell_type == "code" for o in cell.outputs]
    assert [o for o in outputs if o.output_type == "error"] == []
    with zipfile.ZipFile(tmp_path / "logbert_output.zip") as archive:
        assert set(archive.namelist()) == set(OUTPUT_FILES)
        metrics = json.loads(archive.read("metrics.json"))
    assert metrics["parity"]["passed"] is True
    assert metrics["environment"]["device"] in ("cpu", "cuda")


def _install_settings() -> dict[str, list[str]]:
    """The list constants (EXTRAS, OVERRIDES) of the Kaggle notebook's install cell."""
    notebook = nbformat.read(KAGGLE_NOTEBOOK, as_version=4)
    (cell,) = [c for c in notebook.cells if c.cell_type == "code" and "OVERRIDES = " in c.source]
    return {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in ast.parse(cell.source).body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        if isinstance(node.value, ast.List)
    }


def test_the_kaggle_install_overrides_the_same_pins_as_the_repo() -> None:
    """pip refuses logad without the repo's uv override (found on Kaggle in task 2.7)."""
    workspace = tomllib.loads((ML.parent / "pyproject.toml").read_text(encoding="utf-8"))
    assert _install_settings()["OVERRIDES"] == workspace["tool"]["uv"]["override-dependencies"]


def test_the_kaggle_install_adds_the_train_extras_except_pytorch() -> None:
    project = tomllib.loads((ML / "pyproject.toml").read_text(encoding="utf-8"))
    train = project["project"]["optional-dependencies"]["train"]
    assert _install_settings()["EXTRAS"] == [r for r in train if not r.startswith("torch")]
