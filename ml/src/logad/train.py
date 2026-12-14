"""Fit the baseline models and score the validation and test sessions.

Rules this module enforces:

- Unsupervised models are fitted on **normal training sessions only**.
- Only the supervised reference model sees labels.
- The summary reports **validation** numbers only. Test scores are saved for the
  final evaluation (task 1.6) but not looked at while models are developed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import joblib
import polars as pl
from sklearn.metrics import average_precision_score

from logad.features import feature_matrix
from logad.files import write_json
from logad.models import AnomalyScorer, default_models
from logad.schemas import SCORES, validated

log = logging.getLogger(__name__)

SCORED_SPLITS = ("val", "test")


@dataclass(frozen=True)
class TrainResult:
    model: str
    title: str
    supervised: bool
    train_sessions: int
    fit_seconds: float
    default_threshold: float | None
    default_rule: str | None
    val_average_precision: float  # threshold-free; 1.0 = every anomaly ranked above every normal
    params: dict[str, object]


def score_column(model: AnomalyScorer) -> str:
    return f"score_{model.name}"


def train_and_score(
    features: pl.DataFrame, models: list[AnomalyScorer]
) -> tuple[pl.DataFrame, list[TrainResult]]:
    """Fit every model on the train split; return val/test scores and one result per model."""
    train = features.filter(pl.col("split") == "train")
    x_train, y_train = feature_matrix(train)
    x_normal, _ = feature_matrix(train.filter(~pl.col("is_anomaly")))

    scored = features.filter(pl.col("split").is_in(SCORED_SPLITS))
    x_scored, _ = feature_matrix(scored)
    scores = scored.select("session_id", "split", "is_anomaly")
    is_val = (scores["split"] == "val").to_numpy()
    y_val = scores["is_anomaly"].to_numpy()[is_val]

    results = []
    for model in models:
        started = time.perf_counter()
        if model.supervised:
            model.fit(x_train, y_train)
            n_train = len(x_train)
        else:
            model.fit(x_normal)
            n_train = len(x_normal)
        fit_seconds = time.perf_counter() - started

        model_scores = model.score(x_scored)
        scores = scores.with_columns(pl.Series(score_column(model), model_scores))
        result = TrainResult(
            model=model.name,
            title=model.title,
            supervised=model.supervised,
            train_sessions=n_train,
            fit_seconds=round(fit_seconds, 2),
            default_threshold=model.default_threshold,
            default_rule=model.default_rule,
            val_average_precision=round(
                float(average_precision_score(y_val, model_scores[is_val])), 4
            ),
            params=model.params(),
        )
        log.info(
            "%s: fitted on %s sessions in %.1f s, val AP %.4f",
            model.name,
            f"{n_train:,}",
            fit_seconds,
            result.val_average_precision,
        )
        results.append(result)
    return scores, results


def train_hdfs(
    features_path: Path,
    model_dir: Path,
    scores_path: Path,
    settings: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[TrainResult]:
    """features.parquet -> one .joblib per model, scores.parquet and train_summary.json.

    ``settings``: model name -> constructor arguments (params.yaml, section ``models``).
    """
    models = default_models(settings)
    scores, results = train_and_score(pl.read_parquet(features_path), models)

    model_dir.mkdir(parents=True, exist_ok=True)
    for model in models:
        # joblib is pickle: load only files this pipeline wrote. The detector serves ONNX instead.
        joblib.dump(model, model_dir / f"{model.name}.joblib", compress=3)
    validated(SCORES, scores)
    scores_path.parent.mkdir(parents=True, exist_ok=True)
    scores.write_parquet(scores_path, compression="zstd")
    summary = [asdict(r) for r in results]
    write_json(model_dir / "train_summary.json", summary)
    return results
