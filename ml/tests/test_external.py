"""Tests for importing the Kaggle notebook's zip (``logad import-external``). Needs ml[train].

A tiny LogBERT model is trained once, exactly as the notebook does it (upload file
without test labels, ``logbert.run``, ``kaggle.zip_output``); each test then
imports that zip, or a copy with one thing changed.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import polars as pl
import pytest

pytest.importorskip("torch")
pytest.importorskip("onnxscript")

from logad import cli, kaggle, logbert
from logad.external import (
    EXPERIMENT,
    IMPORT_FILE,
    ImportCheckError,
    import_logbert,
    log_import,
)
from logad.files import sha256
from logad.schemas import SCORES, SPLITS, validated

TINY = {
    "d_model": 16, "heads": 2, "layers": 1, "ff_dim": 32, "dropout": 0.0, "max_len": 16,
    "epochs": 10, "samples_per_epoch": 512, "batch_size": 64, "learning_rate": 0.01,
    "top_g_grid": [1, 2],
}  # fmt: skip
NORMAL = [[1, 2, 3, 4], [1, 2, 2, 3, 4]]


def _sessions() -> pl.DataFrame:
    """The laptop's sessions: labels for every split, test included."""
    rows: list[tuple[str, list[int], bool, str]] = [
        (f"blk_{i}", NORMAL[i % 5 == 0], False, "train") for i in range(60)
    ]
    rows += [
        ("blk_200", [1, 2, 3, 4], False, "val"),
        ("blk_201", [1, 7, 7], True, "val"),
        ("blk_202", [1, 2], True, "val"),
        ("blk_203", [1, 2, 2, 3, 4], False, "val"),
        ("blk_300", [1, 2, 2, 3, 4], False, "test"),
        ("blk_301", [1, 3, 2, 4], True, "test"),
    ]
    return pl.DataFrame(
        rows,
        schema={
            "session_id": pl.String,
            "template_ids": pl.List(pl.UInt32),
            "is_anomaly": pl.Boolean,
            "split": SPLITS,
        },
        orient="row",
    ).with_columns(length=pl.col("template_ids").list.len().cast(pl.UInt32))


@pytest.fixture(scope="module")
def kaggle_zip(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """The laptop's sessions file, and the zip the notebook made from its upload file."""
    root = tmp_path_factory.mktemp("external")
    sessions = root / "sessions.parquet"
    _sessions().write_parquet(sessions)
    upload = root / kaggle.SESSIONS_FILE
    kaggle.bundle_sessions(sessions, upload)
    logbert.run(upload, root / "notebook", TINY)
    archive = kaggle.zip_output(root / "notebook", root / kaggle.OUTPUT_ZIP)
    return {"sessions": sessions, "zip": archive}


def _changed(source: Path, out: Path, **replace: bytes) -> Path:
    """A copy of the zip with some members' bytes replaced (``name_with_dots`` -> bytes)."""
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(out, "w") as copy:
        for name in original.namelist():
            key = name.replace(".", "_")
            copy.writestr(name, replace.pop(key) if key in replace else original.read(name))
        for key, data in replace.items():  # names not in the original: extra members
            copy.writestr(key, data)
    return out


def _member(source: Path, name: str) -> bytes:
    with zipfile.ZipFile(source) as archive:
        return archive.read(name)


def _import(paths: dict[str, Path], zip_path: Path, root: Path) -> tuple[Path, Path]:
    model_dir, scores = root / "models" / "hdfs_v1_logbert", root / "scores_logbert.parquet"
    import_logbert(zip_path, paths["sessions"], model_dir, scores)
    return model_dir, scores


# ---------------------------------------------------------------- a good zip


def test_a_good_zip_is_imported_with_the_local_labels(
    kaggle_zip: dict[str, Path], tmp_path: Path
) -> None:
    model_dir = tmp_path / "models" / "hdfs_v1_logbert"
    scores_path = tmp_path / "scores_logbert.parquet"

    report = import_logbert(kaggle_zip["zip"], kaggle_zip["sessions"], model_dir, scores_path)

    assert sorted(p.name for p in model_dir.iterdir()) == sorted(
        [*kaggle.OUTPUT_FILES, IMPORT_FILE]
    )
    scores = validated(SCORES, pl.read_parquet(scores_path))
    assert scores["session_id"].to_list() == [
        "blk_200", "blk_201", "blk_202", "blk_203", "blk_300", "blk_301",
    ]  # fmt: skip
    assert scores["is_anomaly"].to_list() == [False, True, True, False, False, True]  # test too
    assert (report.sessions, report.distinct_sequences, report.scores_differing) == (6, 5, 0)
    assert report.val_average_precision == report.reported_val_average_precision
    assert report.zip_sha256 == sha256(kaggle_zip["zip"])
    assert report.environment["device"] == "cpu"
    saved = json.loads((model_dir / IMPORT_FILE).read_text(encoding="utf-8"))
    assert saved["onnx_sha256"] == sha256(model_dir / "logbert.onnx")


def test_no_test_metric_is_computed(kaggle_zip: dict[str, Path], tmp_path: Path) -> None:
    model_dir, _ = _import(kaggle_zip, kaggle_zip["zip"], tmp_path)

    saved = json.loads((model_dir / IMPORT_FILE).read_text(encoding="utf-8"))
    assert not [key for key in saved if key.startswith("test")]


# ---------------------------------------------------------------- zips that are refused


@pytest.mark.parametrize(
    "extra",
    [{"../outside.txt": b"x"}, {"notes.txt": b"x"}],
)
def test_a_zip_with_other_files_is_refused_and_nothing_is_written(
    kaggle_zip: dict[str, Path], tmp_path: Path, extra: dict[str, bytes]
) -> None:
    bad = _changed(kaggle_zip["zip"], tmp_path / "bad.zip", **extra)

    with pytest.raises(ImportCheckError, match="expected exactly"):
        _import(kaggle_zip, bad, tmp_path)
    assert not (tmp_path / "models").exists() or not any((tmp_path / "models").iterdir())
    assert not (tmp_path / "outside.txt").exists()
    assert not (tmp_path / "scores_logbert.parquet").exists()


def test_a_zip_missing_a_file_is_refused(kaggle_zip: dict[str, Path], tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(kaggle_zip["zip"]) as original, zipfile.ZipFile(bad, "w") as copy:
        for name in original.namelist():
            if name != "logbert.onnx":
                copy.writestr(name, original.read(name))

    with pytest.raises(ImportCheckError, match="expected exactly"):
        _import(kaggle_zip, bad, tmp_path)


def test_scores_that_onnx_runtime_does_not_reproduce_are_refused(
    kaggle_zip: dict[str, Path], tmp_path: Path
) -> None:
    scores = pl.read_parquet(io.BytesIO(_member(kaggle_zip["zip"], "scores_logbert.parquet")))
    tampered = io.BytesIO()
    scores.with_columns(pl.col("score_logbert") + 1).write_parquet(tampered)
    bad = _changed(
        kaggle_zip["zip"], tmp_path / "bad.zip", scores_logbert_parquet=tampered.getvalue()
    )

    with pytest.raises(ImportCheckError, match="another score"):
        _import(kaggle_zip, bad, tmp_path)


def test_a_reported_validation_ap_the_local_labels_do_not_give_is_refused(
    kaggle_zip: dict[str, Path], tmp_path: Path
) -> None:
    metrics = json.loads(_member(kaggle_zip["zip"], "metrics.json"))
    metrics["val_average_precision"] = 0.123
    bad = _changed(
        kaggle_zip["zip"], tmp_path / "bad.zip", metrics_json=json.dumps(metrics).encode()
    )

    with pytest.raises(ImportCheckError, match=r"reported 0\.123"):
        _import(kaggle_zip, bad, tmp_path)


def test_a_failed_notebook_onnx_check_is_refused(
    kaggle_zip: dict[str, Path], tmp_path: Path
) -> None:
    metrics = json.loads(_member(kaggle_zip["zip"], "metrics.json"))
    metrics["parity"]["passed"] = False
    bad = _changed(
        kaggle_zip["zip"], tmp_path / "bad.zip", metrics_json=json.dumps(metrics).encode()
    )

    with pytest.raises(ImportCheckError, match="ONNX check failed"):
        _import(kaggle_zip, bad, tmp_path)


def test_other_local_sessions_are_refused(kaggle_zip: dict[str, Path], tmp_path: Path) -> None:
    other = _sessions().filter(pl.col("session_id") != "blk_301")
    sessions = tmp_path / "other_sessions.parquet"
    other.write_parquet(sessions)

    with pytest.raises(ImportCheckError, match="another sessions file"):
        import_logbert(kaggle_zip["zip"], sessions, tmp_path / "m", tmp_path / "s.parquet")


def test_a_session_in_another_split_is_refused(kaggle_zip: dict[str, Path], tmp_path: Path) -> None:
    moved = _sessions().with_columns(
        split=pl.when(pl.col("session_id") == "blk_203")
        .then(pl.lit("test"))
        .otherwise(pl.col("split"))
        .cast(SPLITS)
    )
    sessions = tmp_path / "moved.parquet"
    moved.write_parquet(sessions)

    with pytest.raises(ImportCheckError, match="another split"):
        import_logbert(kaggle_zip["zip"], sessions, tmp_path / "m", tmp_path / "s.parquet")


def test_a_refused_zip_leaves_the_earlier_import_alone(
    kaggle_zip: dict[str, Path], tmp_path: Path
) -> None:
    model_dir, scores = _import(kaggle_zip, kaggle_zip["zip"], tmp_path)
    before = {p.name: p.read_bytes() for p in model_dir.iterdir()}
    bad = _changed(kaggle_zip["zip"], tmp_path / "bad.zip", notes_txt=b"x")

    with pytest.raises(ImportCheckError):
        _import(kaggle_zip, bad, tmp_path)

    assert {p.name: p.read_bytes() for p in model_dir.iterdir()} == before
    assert scores.is_file()
    assert [p.name for p in model_dir.parent.iterdir()] == ["hdfs_v1_logbert"]  # no staging left


# ---------------------------------------------------------------- MLflow


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A local MLflow store in a temp folder (MLflow 3 refuses one unless allowed)."""
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    return (tmp_path / "mlruns").as_uri()


def test_the_import_is_logged_once_per_zip(
    kaggle_zip: dict[str, Path], tmp_path: Path, store: str
) -> None:
    import mlflow

    model_dir = tmp_path / "models" / "hdfs_v1_logbert"
    report = import_logbert(
        kaggle_zip["zip"], kaggle_zip["sessions"], model_dir, tmp_path / "s.parquet"
    )

    run_id, existed = log_import(report, model_dir, uri=store)
    again, existed_again = log_import(report, model_dir, uri=store)

    assert (existed, existed_again, again) == (False, True, run_id)
    client = mlflow.MlflowClient(store)
    run = client.get_run(run_id)
    assert client.get_experiment(run.info.experiment_id).name == EXPERIMENT
    assert run.data.tags["zip_sha256"] == report.zip_sha256
    assert run.data.tags["trained.device"] == "cpu"
    assert run.data.metrics["val_average_precision"] == report.val_average_precision
    assert run.data.params["epochs"] == str(TINY["epochs"])
    assert not [m for m in run.data.metrics if m.startswith("test")]
    assert len(client.get_metric_history(run_id, "train_loss")) == TINY["epochs"]
    logged = {a.path for a in client.list_artifacts(run_id, "model")}
    assert logged == {f"model/{n}" for n in (*kaggle.OUTPUT_FILES, IMPORT_FILE)}


# ---------------------------------------------------------------- the command


def _args(paths: dict[str, Path], zip_path: Path, root: Path) -> list[str]:
    return [
        "import-external",
        "--zip", str(zip_path),
        "--sessions", str(paths["sessions"]),
        "--model-dir", str(root / "models" / "hdfs_v1_logbert"),
        "--scores", str(root / "scores_logbert.parquet"),
    ]  # fmt: skip


def test_the_command_imports_without_mlflow_when_asked(
    kaggle_zip: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([*_args(kaggle_zip, kaggle_zip["zip"], tmp_path), "--no-track"]) == 0
    assert "0 differ" in capsys.readouterr().out


def test_the_command_fails_when_mlflow_is_not_answering(
    kaggle_zip: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")  # nothing listens there

    assert cli.main(_args(kaggle_zip, kaggle_zip["zip"], tmp_path)) == 1
    out = capsys.readouterr().out
    assert "not logged" in out
    assert (tmp_path / "scores_logbert.parquet").is_file()  # the import itself is done


def test_the_command_explains_a_missing_or_refused_zip(
    kaggle_zip: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(_args(kaggle_zip, tmp_path / "none.zip", tmp_path)) == 1
    assert "run the Kaggle notebook" in capsys.readouterr().out
    bad = _changed(kaggle_zip["zip"], tmp_path / "bad.zip", notes_txt=b"x")
    assert cli.main(_args(kaggle_zip, bad, tmp_path)) == 1
    assert "import refused" in capsys.readouterr().out
