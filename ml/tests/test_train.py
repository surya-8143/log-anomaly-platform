"""Tests for the training loop: who sees which data, and what gets saved."""

from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar, Self

import joblib
import numpy as np
import polars as pl
import pytest

from logad.models import AnomalyScorer
from logad.models.base import Labels, Matrix
from logad.schemas import SPLITS
from logad.train import train_and_score, train_hdfs


class _Spy(AnomalyScorer):
    """Records what fit() received; scores a row by its first feature."""

    name: ClassVar[str] = "spy"
    title: ClassVar[str] = "Spy"

    def fit(self, x: Matrix, y: Labels | None = None) -> Self:
        self.fit_x, self.fit_y = x, y
        return self

    def score(self, x: Matrix) -> Matrix:
        return x[:, 0].astype(np.float64)


class _SupervisedSpy(_Spy):
    name: ClassVar[str] = "supervised_spy"
    supervised: ClassVar[bool] = True


@pytest.fixture
def features() -> pl.DataFrame:
    # T1 is high exactly for anomalies, so a model scoring by T1 ranks them perfectly.
    rows = [
        ("blk_1", "train", False, 0, 3),
        ("blk_2", "train", True, 9, 1),
        ("blk_3", "train", False, 1, 2),
        ("blk_4", "val", False, 0, 2),
        ("blk_5", "val", True, 7, 1),
        ("blk_6", "test", True, 0, 5),  # mis-ranked in test, which must not affect val AP
        ("blk_7", "test", False, 6, 1),
    ]
    return pl.DataFrame(
        rows, schema=["session_id", "split", "is_anomaly", "T1", "T2"], orient="row"
    ).cast({"T1": pl.UInt32, "T2": pl.UInt32})


def test_unsupervised_models_see_only_normal_training_sessions(features: pl.DataFrame) -> None:
    spy = _Spy()

    train_and_score(features, [spy])

    np.testing.assert_array_equal(spy.fit_x, [[0, 3], [1, 2]])  # blk_1 and blk_3
    assert spy.fit_y is None


def test_the_supervised_reference_sees_all_training_sessions_with_labels(
    features: pl.DataFrame,
) -> None:
    spy = _SupervisedSpy()

    train_and_score(features, [spy])

    assert len(spy.fit_x) == 3
    assert spy.fit_y is not None
    assert spy.fit_y.tolist() == [False, True, False]


def test_scores_cover_val_and_test_and_summary_uses_val_only(features: pl.DataFrame) -> None:
    scores, [result] = train_and_score(features, [_Spy()])

    assert scores["session_id"].to_list() == ["blk_4", "blk_5", "blk_6", "blk_7"]
    assert scores["score_spy"].to_list() == [0.0, 7.0, 0.0, 6.0]
    assert result.val_average_precision == 1.0  # test is mis-ranked, but not reported
    assert result.train_sessions == 2


def test_train_hdfs_saves_models_scores_and_summary(tmp_path: Path) -> None:
    rng = np.random.default_rng(0)
    n = 600
    counts = rng.poisson(lam=[4, 2, 2, 1], size=(n, 4))
    is_anomaly = counts[:, 3] >= 3  # about 8 %, so val has positives
    features = pl.DataFrame(
        {
            "session_id": [f"blk_{i}" for i in range(n)],
            "split": ["train"] * 400 + ["val"] * 100 + ["test"] * 100,
            "is_anomaly": is_anomaly,
            **{f"T{j}": counts[:, j].astype(np.uint32) for j in range(4)},
        },
        schema_overrides={"split": SPLITS},
    )
    features.write_parquet(tmp_path / "features.parquet")

    results = train_hdfs(
        tmp_path / "features.parquet", tmp_path / "models", tmp_path / "scores.parquet"
    )

    assert [r.model for r in results] == ["pca", "iforest", "logreg_reference"]
    for r in results:
        model = joblib.load(tmp_path / "models" / f"{r.model}.joblib")
        assert model.name == r.model
    scores = pl.read_parquet(tmp_path / "scores.parquet")
    assert scores.height == 200
    assert {"score_pca", "score_iforest", "score_logreg_reference"} <= set(scores.columns)
    summary = json.loads((tmp_path / "models" / "train_summary.json").read_text())
    assert summary[2]["supervised"] is True
