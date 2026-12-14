"""Import a model trained elsewhere (the Kaggle notebook's zip) into the local pipeline (ADR 0013).

``import_logbert`` takes ``logbert_output.zip`` and checks it before trusting it:

1. **Unpack** only the files the notebook writes, by name. Nothing else in the zip
   is written, so a zip cannot place files anywhere else.
2. **Check it against the local data.** The scored sessions must be exactly the
   local validation and test sessions, in the same splits; ONNX Runtime here must
   give every session the notebook's score; the validation AP from the local
   labels must be the one the notebook reported; the notebook's own ONNX check
   must have passed.
3. **Join the local labels** (test included: they never left the laptop) into a
   scores file shaped like every other training stage's.

The files land in place only after every check passed. No test metric is computed
here: the test split is measured once, by ``evaluate`` (ADR 0005). ``log_import``
logs the import to MLflow, once per zip.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import polars as pl
from sklearn.metrics import average_precision_score

from logad.files import write_json
from logad.kaggle import OUTPUT_FILES
from logad.runtime import LogBERTRuntime
from logad.schemas import SCORES, validated
from logad.train import SCORED_SPLITS

log = logging.getLogger(__name__)

NAME = "logbert"
SCORE = f"score_{NAME}"
EXPERIMENT = "hdfs_v1_external"
IMPORT_FILE = "import.json"
#: Largest file accepted from the zip (the real ones are a few MB): no zip bombs.
MAX_MEMBER_BYTES = 256 * 1024 * 1024
#: metrics.json rounds the validation AP to 4 decimals.
AP_TOLERANCE = 1e-4


class ImportCheckError(ValueError):
    """The zip is not what the notebook writes, or does not match the local data."""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def unpack(zip_path: Path, dest: Path) -> None:
    """Write the notebook's files from the zip to ``dest``, and nothing else."""
    with zipfile.ZipFile(zip_path) as archive:
        members = {info.filename: info for info in archive.infolist()}
        if set(members) != set(OUTPUT_FILES):
            raise ImportCheckError(
                f"{zip_path.name} holds {sorted(members)}; expected exactly"
                f" {sorted(OUTPUT_FILES)}. Download logbert_output.zip itself."
            )
        too_big = sorted(n for n, i in members.items() if i.file_size > MAX_MEMBER_BYTES)
        if too_big:
            raise ImportCheckError(f"{too_big} larger than {MAX_MEMBER_BYTES:,} bytes")
        dest.mkdir(parents=True, exist_ok=True)
        for name in OUTPUT_FILES:  # fixed names: a path stored in the zip is never used
            (dest / name).write_bytes(archive.read(name))


@dataclass(frozen=True)
class ImportReport:
    """What was imported and what was checked; written to ``import.json``."""

    model: str
    zip_sha256: str
    onnx_sha256: str
    sessions: int  # validation and test sessions with a score
    distinct_sequences: int  # re-scored here with ONNX Runtime
    scores_differing: int  # sessions whose local score is not the notebook's (always 0 here)
    val_average_precision: float  # from the local labels
    reported_val_average_precision: float  # from metrics.json
    top_g: int
    environment: dict[str, str]  # where it was trained (metrics.json)


def check_against_local(
    model_dir: Path, sessions_path: Path, zip_sha256: str
) -> tuple[pl.DataFrame, ImportReport]:
    """Compare the unpacked output with the local sessions; return the labelled scores.

    Raises ``ImportCheckError`` naming the first check that fails.
    """
    metrics = _read_json(model_dir / "metrics.json")
    summary = _read_json(model_dir / "train_summary.json")
    if metrics.get("model") != NAME or [m.get("model") for m in summary] != [NAME]:
        raise ImportCheckError(f"not a {NAME} output: metrics.json says {metrics.get('model')!r}")
    if not metrics.get("parity", {}).get("passed", False):
        raise ImportCheckError("the notebook's own ONNX check failed (metrics.json: parity)")

    local = pl.read_parquet(
        sessions_path, columns=["session_id", "split", "template_ids", "is_anomaly"]
    ).filter(pl.col("split").is_in(SCORED_SPLITS))
    scored = pl.read_parquet(model_dir / f"scores_{NAME}.parquet")
    only_local = local.join(scored, on="session_id", how="anti").height
    only_scored = scored.join(local, on="session_id", how="anti").height
    if only_local or only_scored or scored["session_id"].n_unique() != scored.height:
        raise ImportCheckError(
            f"the output scores {scored.height:,} sessions, the local val/test has"
            f" {local.height:,} ({only_scored:,} unknown here, {only_local:,} missing):"
            " was it trained on another sessions file?"
        )
    joined = local.join(
        scored.select("session_id", pl.col("split").cast(pl.String).alias("their_split"), SCORE),
        on="session_id",
        how="left",
        maintain_order="left",
    )
    moved = joined.filter(pl.col("split").cast(pl.String) != pl.col("their_split")).height
    if moved:
        raise ImportCheckError(f"{moved:,} sessions are in another split than locally")

    runtime = LogBERTRuntime(model_dir / f"{NAME}.onnx", threads=0)  # all cores: a batch job
    distinct = joined.select("template_ids").unique(maintain_order=True)
    distinct = distinct.with_columns(
        pl.Series("local_score", runtime.score(distinct["template_ids"].to_list()))
    )
    joined = joined.join(distinct, on="template_ids", how="left", maintain_order="left")
    differing = joined.filter(pl.col("local_score") != pl.col(SCORE)).height
    if differing:
        raise ImportCheckError(
            f"ONNX Runtime here gives {differing:,} sessions another score than the notebook"
        )

    val = joined.filter(pl.col("split") == "val")
    val_ap = round(float(average_precision_score(val["is_anomaly"], val[SCORE])), 4)
    reported = float(metrics["val_average_precision"])
    if abs(val_ap - reported) > AP_TOLERANCE:
        raise ImportCheckError(
            f"validation AP from the local labels is {val_ap}; the notebook reported {reported}"
        )

    scores = validated(SCORES, joined.select("session_id", "split", "is_anomaly", SCORE))
    report = ImportReport(
        model=NAME,
        zip_sha256=zip_sha256,
        onnx_sha256=sha256(model_dir / f"{NAME}.onnx"),
        sessions=scores.height,
        distinct_sequences=distinct.height,
        scores_differing=differing,
        val_average_precision=val_ap,
        reported_val_average_precision=reported,
        top_g=int(metrics["top_g"]),
        environment={str(k): str(v) for k, v in metrics.get("environment", {}).items()},
    )
    return scores, report


def import_logbert(
    zip_path: Path, sessions_path: Path, model_dir: Path, scores_path: Path
) -> ImportReport:
    """Check the notebook's zip and put its model and labelled scores in the pipeline.

    Writes ``model_dir`` (the six files and ``import.json``) and ``scores_path``,
    replacing an earlier import, only if every check passes.
    """
    staging = model_dir.with_name(f".{model_dir.name}.staging")
    shutil.rmtree(staging, ignore_errors=True)
    try:
        unpack(zip_path, staging)
        scores, report = check_against_local(staging, sessions_path, sha256(zip_path))
        write_json(staging / IMPORT_FILE, asdict(report))
        shutil.rmtree(model_dir, ignore_errors=True)
        staging.rename(model_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    scores_path.parent.mkdir(parents=True, exist_ok=True)
    scores.write_parquet(scores_path, compression="zstd")
    log.info(
        "imported %s: %s sessions, val AP %.4f, all scores match ONNX Runtime here",
        NAME,
        f"{report.sessions:,}",
        report.val_average_precision,
    )
    return report


# ---------------------------------------------------------------- MLflow


def run_metrics(metrics: dict[str, Any], report: ImportReport) -> dict[str, float]:
    """The numbers logged with the run (validation only, like every training run)."""
    values = {
        "val_average_precision": report.val_average_precision,
        "top_g": float(report.top_g),
        "train_sessions": float(metrics["train_sessions"]),
        "fit_seconds": float(metrics["fit_seconds"]),
        "score_seconds": float(metrics["score_seconds"]),
        "final_loss": float(metrics["final_loss"]),
        "parity_max_abs_logit_diff": float(metrics["parity"]["max_abs_logit_diff"]),
        "onnx_bytes": float(metrics["bytes"]["onnx"]),
        "pt_bytes": float(metrics["bytes"]["pt"]),
    }
    for g, ap in metrics.get("val_average_precision_by_g", {}).items():
        values[f"val_average_precision_g{g}"] = float(ap)
    return values


def log_import(report: ImportReport, model_dir: Path, *, uri: str) -> tuple[str, bool]:
    """Log the imported model to MLflow, once per zip.

    Returns the run's id, and whether that run already existed: importing the same
    zip again finds its run by the zip's SHA-256 instead of logging a duplicate.
    """
    import mlflow  # heavy: only when logging

    from logad.tracking import flatten, git_commit

    mlflow.set_tracking_uri(uri)
    experiment = mlflow.set_experiment(EXPERIMENT)
    earlier = mlflow.search_runs(
        experiment_ids=[experiment.experiment_id],
        filter_string=f"tags.zip_sha256 = '{report.zip_sha256}'",
        output_format="list",
    )
    if earlier:
        run_id: str = earlier[0].info.run_id
        return run_id, True

    metrics = _read_json(model_dir / "metrics.json")
    meta = _read_json(model_dir / f"{NAME}.json")
    trained_on = report.environment.get("gpu", "none")
    with mlflow.start_run(run_name=f"{NAME} ({'GPU' if trained_on != 'none' else 'CPU'})") as run:
        mlflow.set_tags(
            {
                "model": NAME,
                "zip_sha256": report.zip_sha256,
                "onnx_sha256": report.onnx_sha256,
                "git_commit": git_commit() or "unknown",  # the code that imported it
                **{f"trained.{k}": v for k, v in report.environment.items()},
            }
        )
        mlflow.log_params(flatten(meta["settings"]))
        mlflow.log_metrics(run_metrics(metrics, report))
        for epoch, loss in enumerate(meta["training"]["loss_by_epoch"], start=1):
            mlflow.log_metric("train_loss", float(loss), step=epoch)
        for name in (*OUTPUT_FILES, IMPORT_FILE):
            mlflow.log_artifact(str(model_dir / name), artifact_path="model")
        run_id = run.info.run_id
    log.info("logged run %s to %s (experiment %s)", run_id, uri, EXPERIMENT)
    return run_id, False
