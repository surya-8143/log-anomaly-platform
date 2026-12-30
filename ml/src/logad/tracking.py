"""Log pipeline results to an MLflow tracking server (ADR 0006).

Logging is on when ``MLFLOW_TRACKING_URI`` is set; the local stack's server is
``http://127.0.0.1:5000`` (in ``.env``, started with ``task up PROFILES=ml``).
Each evaluation becomes one parent run with one child run per model, in the
experiment named after the dataset:

- parent: every pipeline setting (params.yaml), the git commit, the benchmark
  page, its figures and the metrics files;
- child: the model's settings, its validation and test metrics, and the model files.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.error import URLError
from urllib.request import urlopen

if TYPE_CHECKING:  # it draws figures, which the retraining does not (ADR 0107)
    from logad.evaluate import ModelReport, OperatingPoint

log = logging.getLogger(__name__)

HEALTH_TIMEOUT_SECONDS = 3


def tracking_uri() -> str | None:
    """The configured tracking server, or None when tracking is off."""
    return os.environ.get("MLFLOW_TRACKING_URI") or None


def server_is_up(uri: str) -> bool:
    """True if an HTTP tracking server answers its health check (other stores: always)."""
    if not uri.startswith(("http://", "https://")):
        return True
    try:
        with urlopen(f"{uri.rstrip('/')}/health", timeout=HEALTH_TIMEOUT_SECONDS) as response:  # noqa: S310 (scheme checked above)
            return bool(response.status == 200)
    except (URLError, OSError):
        return False


def git_commit() -> str | None:
    """The commit of this code: the image says it (ml/Dockerfile), or git does in a checkout.
    None if neither knows."""
    if commit := os.environ.get("GIT_COMMIT"):
        return commit
    git = shutil.which("git")
    if git is None:
        return None
    result = subprocess.run(  # noqa: S603 (fixed arguments, no user input)
        [git, "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def flatten(params: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    """``{"models": {"pca": {"variance": 0.95}}}`` -> ``{"models.pca.variance": 0.95}``."""
    flat: dict[str, Any] = {}
    for key, value in params.items():
        name = f"{prefix}{key}"
        if isinstance(value, Mapping):
            flat.update(flatten(value, prefix=f"{name}."))
        else:
            flat[name] = value
    return flat


def model_metrics(report: ModelReport, trained: Mapping[str, Any]) -> dict[str, float]:
    """The numbers logged for one model run."""

    def point(prefix: str, p: OperatingPoint) -> dict[str, float]:
        return {
            f"{prefix}_precision": p.precision,
            f"{prefix}_recall": p.recall,
            f"{prefix}_f1": p.f1,
            f"{prefix}_false_alert_rate": p.false_alert_rate,
        }

    metrics = {
        "val_average_precision": report.val_average_precision,
        "test_average_precision": report.test_average_precision,
        "threshold": report.test.threshold,
        "test_f1_ci_low": report.test_f1_ci95[0],
        "test_f1_ci_high": report.test_f1_ci95[1],
        **point("val", report.val),
        **point("test", report.test),
    }
    if report.default_test is not None:
        metrics.update(point("default_rule_test", report.default_test))
    for key in ("fit_seconds", "train_sessions"):
        if key in trained:
            metrics[key] = float(trained[key])
    return metrics


def model_files(model_dirs: Iterable[Path], model: str) -> list[Path]:
    """The files named ``<model>.<extension>`` in these folders, sorted."""
    return sorted(
        path for folder in model_dirs for path in folder.glob(f"{model}.*") if path.is_file()
    )


def log_evaluation(
    reports: list[ModelReport],
    trained: Iterable[Mapping[str, Any]],
    *,
    uri: str,
    experiment: str,
    params: Mapping[str, Any],
    files: Iterable[Path],
    model_dirs: Iterable[Path] = (),
) -> str:
    """Log one evaluation to MLflow. Returns the parent run's id.

    A model's files are the ones named after it in ``model_dirs``
    (``pca.joblib``; ``deeplog.pt`` and ``deeplog.json``).
    """
    import mlflow  # heavy: only when tracking is on

    by_name = {t["model"]: t for t in trained}
    model_dirs = list(model_dirs)
    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment(experiment)
    with mlflow.start_run(run_name=f"{experiment} pipeline") as parent:
        mlflow.set_tags({"dataset": experiment, "git_commit": git_commit() or "unknown"})
        mlflow.log_params(flatten(params))
        for path in files:
            mlflow.log_artifact(str(path))
        for report in reports:
            info = by_name.get(report.model, {})
            with mlflow.start_run(run_name=report.model, nested=True):
                mlflow.set_tags(
                    {
                        "model": report.model,
                        "title": report.title,
                        "supervised": str(report.supervised).lower(),
                        "default_rule": report.default_rule or "none",
                    }
                )
                mlflow.log_params(dict(info.get("params", {})))
                mlflow.log_metrics(model_metrics(report, info))
                for model_file in model_files(model_dirs, report.model):
                    mlflow.log_artifact(str(model_file), artifact_path="model")
        run_id: str = parent.info.run_id
    log.info("logged run %s to %s (experiment %s)", run_id, uri, experiment)
    return run_id
