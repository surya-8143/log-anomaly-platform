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
from nbclient.exceptions import CellExecutionError

from logad import cli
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
    _local_kaggle_env(monkeypatch, sessions, tmp_path / "logbert")

    notebook = nbformat.read(KAGGLE_NOTEBOOK, as_version=4)
    assert all(c.get("outputs", []) == [] for c in notebook.cells)  # committed without outputs
    # Kaggle's kernel holds an older NumPy: the kernel itself must not import logad's stack.
    code = "\n".join(c.source for c in notebook.cells if c.cell_type == "code")
    assert "import torch" not in code
    assert "from logad" not in code
    assert "import logad" not in code
    _run_kaggle_notebook(notebook)

    outputs = [o for cell in notebook.cells if cell.cell_type == "code" for o in cell.outputs]
    assert [o for o in outputs if o.output_type == "error"] == []
    printed = "".join(o.get("text", "") for o in outputs)
    assert "logbert_output.zip" in printed  # the training process's log reached the notebook
    with zipfile.ZipFile(tmp_path / "logbert_output.zip") as archive:
        assert set(archive.namelist()) == set(OUTPUT_FILES)
        metrics = json.loads(archive.read("metrics.json"))
    assert metrics["parity"]["passed"] is True
    assert metrics["environment"]["device"] in ("cpu", "cuda")


def _run_kaggle_notebook(notebook: nbformat.NotebookNode) -> None:
    NotebookClient(
        notebook,
        timeout=300,
        kernel_name="python3",
        resources={"metadata": {"path": str(KAGGLE_NOTEBOOK.parent)}},
    ).execute()


def _local_kaggle_env(monkeypatch: pytest.MonkeyPatch, sessions: Path, output: Path) -> None:
    """Run as on the laptop (nothing pip-installed), with the given files and a tiny model."""
    for variable in ("KAGGLE_KERNEL_RUN_TYPE", "COLAB_RELEASE_TAG", "COLAB_GPU"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("LOGAD_SESSIONS", str(sessions))
    monkeypatch.setenv("LOGAD_OUTPUT", str(output))
    monkeypatch.setenv("LOGAD_LOGBERT_SETTINGS", json.dumps(TINY_LOGBERT))


@pytest.mark.filterwarnings("ignore:Proactor event loop:RuntimeWarning")
def test_the_kaggle_notebook_stops_and_shows_why_when_training_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("torch")
    _local_kaggle_env(monkeypatch, tmp_path / "missing" / "x.parquet", tmp_path / "logbert")
    notebook = nbformat.read(KAGGLE_NOTEBOOK, as_version=4)
    with pytest.raises(CellExecutionError, match="training stopped"):
        _run_kaggle_notebook(notebook)
    printed = "".join(
        o.get("text", "") for c in notebook.cells if c.cell_type == "code" for o in c.outputs
    )
    assert "no hdfs_v1_sessions.parquet under" in printed  # the process's own error, shown


def test_kaggle_train_writes_the_zip_and_prints_the_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("torch")
    pytest.importorskip("onnxscript")
    sessions = tmp_path / "hdfs_v1_sessions.parquet"
    _kaggle_bundle(sessions)
    _local_kaggle_env(monkeypatch, sessions, tmp_path / "logbert")

    assert cli.main(["kaggle-train"]) == 0

    printed = capsys.readouterr().out
    assert json.loads(printed[: printed.rindex("}") + 1])["parity"]["passed"] is True
    with zipfile.ZipFile(tmp_path / "logbert_output.zip") as archive:
        assert set(archive.namelist()) == set(OUTPUT_FILES)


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
