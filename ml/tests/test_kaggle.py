"""Tests for the Kaggle helpers: the upload file, where the notebook runs, the output zip."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import polars as pl
import pytest

from logad import cli
from logad.kaggle import (
    OUTPUT_FILES,
    SESSIONS_FILE,
    Place,
    bundle_sessions,
    find_sessions,
    where,
    zip_output,
)
from logad.schemas import SPLITS


def _sessions() -> pl.DataFrame:
    return pl.DataFrame(
        [
            ("blk_1", 1, [1, 2], False, "train"),
            ("blk_2", 3, [1, 3, 3], True, "train"),
            ("blk_3", 2, [1, 2], True, "val"),
            ("blk_4", 2, [1, 2], False, "test"),
            ("blk_5", 1, [7], True, "test"),
        ],
        schema={
            "session_id": pl.String,
            "length": pl.UInt32,
            "template_ids": pl.List(pl.UInt32),
            "is_anomaly": pl.Boolean,
            "split": SPLITS,
        },
        orient="row",
    )


def test_the_upload_file_has_four_columns_and_no_test_labels(tmp_path: Path) -> None:
    source = tmp_path / "sessions.parquet"
    _sessions().write_parquet(source)
    out = tmp_path / "kaggle" / SESSIONS_FILE

    info = bundle_sessions(source, out)

    bundle = pl.read_parquet(out)
    assert bundle.columns == ["session_id", "split", "template_ids", "is_anomaly"]
    assert bundle["is_anomaly"].to_list() == [False, True, True, None, None]
    assert bundle["template_ids"].to_list() == _sessions()["template_ids"].to_list()
    assert info["labelled"] == {"train": 2, "val": 1, "test": 0}
    assert info["sessions"] == 5
    assert info["sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()


def test_the_command_writes_the_upload_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "sessions.parquet"
    _sessions().write_parquet(source)
    out = tmp_path / SESSIONS_FILE

    assert cli.main(["kaggle-bundle", "--sessions", str(source), "--out", str(out)]) == 0

    assert out.is_file()
    assert "'test': 0" in capsys.readouterr().out


# ---------------------------------------------------------------- where the notebook runs


def test_kaggle_is_recognised_and_searches_every_attached_dataset() -> None:
    place = where({"KAGGLE_KERNEL_RUN_TYPE": "Batch"}, Path("/kaggle/working"))

    assert place == Place(
        "kaggle", (Path("/kaggle/input"),), Path("/kaggle/working/logbert"), recursive=True
    )


@pytest.mark.parametrize("variable", ["COLAB_RELEASE_TAG", "COLAB_GPU"])
def test_colab_is_recognised(variable: str) -> None:
    place = where({variable: "1"}, Path("/content"))

    assert place.name == "colab"
    assert Path("/content/drive/MyDrive") in place.search
    assert not place.recursive


def test_in_the_repo_the_notebook_folder_is_left_for_ml_data(tmp_path: Path) -> None:
    place = where({}, tmp_path / "ml" / "notebooks")

    assert place.name == "local"
    assert place.search == (tmp_path / "ml" / "data" / "kaggle",)
    assert place.output == tmp_path / "ml" / "data" / "kaggle" / "output"


def test_environment_variables_override_both_paths(tmp_path: Path) -> None:
    env = {
        "KAGGLE_KERNEL_RUN_TYPE": "Interactive",
        "LOGAD_SESSIONS": str(tmp_path / "s.parquet"),
        "LOGAD_OUTPUT": str(tmp_path / "out"),
    }

    place = where(env, tmp_path)

    assert (place.name, place.search, place.output) == (
        "kaggle",
        (tmp_path / "s.parquet",),
        tmp_path / "out",
    )


def test_the_file_is_found_in_a_dataset_sub_folder_only_when_searching_deep(
    tmp_path: Path,
) -> None:
    nested = tmp_path / "my-hdfs-sessions" / SESSIONS_FILE
    nested.parent.mkdir()
    nested.write_bytes(b"x")

    assert find_sessions(Place("kaggle", (tmp_path,), tmp_path, recursive=True)) == nested
    with pytest.raises(FileNotFoundError, match="Add Input"):
        find_sessions(Place("local", (tmp_path,), tmp_path))


def test_a_file_given_directly_is_used(tmp_path: Path) -> None:
    given = tmp_path / "anything.parquet"
    given.write_bytes(b"x")

    assert find_sessions(Place("local", (given,), tmp_path)) == given


# ---------------------------------------------------------------- the output zip


def test_the_zip_holds_every_output_in_order(tmp_path: Path) -> None:
    for name in OUTPUT_FILES:
        (tmp_path / name).write_text(name, encoding="utf-8")

    archive = zip_output(tmp_path, tmp_path / "out.zip")

    with zipfile.ZipFile(archive) as z:
        assert z.namelist() == list(OUTPUT_FILES)
        assert z.read("metrics.json") == b"metrics.json"


def test_a_missing_output_stops_the_zip(tmp_path: Path) -> None:
    (tmp_path / "metrics.json").write_text("{}", encoding="utf-8")

    with pytest.raises(FileNotFoundError, match=r"logbert\.onnx"):
        zip_output(tmp_path, tmp_path / "out.zip")
    assert not (tmp_path / "out.zip").exists()
