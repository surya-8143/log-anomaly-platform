"""The EDA notebook runs from top to bottom.

It runs on a pipeline run over the tiny fixture, so CI needs no dataset. The
numbers are meaningless at that size; the test proves every cell still works.
"""

from __future__ import annotations

from pathlib import Path

import nbformat
import pytest
from nbclient import NotebookClient

from logad.features import featurize_hdfs
from logad.hdfs import parse_log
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
