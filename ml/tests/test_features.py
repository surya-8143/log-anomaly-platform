"""Tests for the event-count matrix, OOV handling and TF-IDF weighting."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from scipy import sparse
from sklearn.pipeline import Pipeline

from logad.features import (
    OOV,
    EventCountVectorizer,
    featurize_hdfs,
    featurize_sessions,
    load_split,
    make_weighting,
    oov_summary,
)
from logad.schemas import SPLITS


def test_counts_each_template_per_session() -> None:
    vectorizer = EventCountVectorizer().fit([[1, 2, 2], [3]])

    counts = vectorizer.transform([[2, 2, 1], [3, 3, 3]]).toarray()

    assert vectorizer.feature_names == ["T1", "T2", "T3", OOV]
    np.testing.assert_array_equal(counts, [[1, 2, 0, 0], [0, 0, 3, 0]])


def test_unseen_templates_go_to_the_oov_column() -> None:
    vectorizer = EventCountVectorizer().fit([[1, 2]])

    counts = vectorizer.transform([[1, 9, 9], [7]]).toarray()

    np.testing.assert_array_equal(counts, [[1, 0, 2], [0, 0, 1]])


def test_without_oov_unseen_templates_are_dropped() -> None:
    vectorizer = EventCountVectorizer(oov=False).fit([[1, 2]])

    counts = vectorizer.transform([[1, 9]]).toarray()

    assert vectorizer.feature_names == ["T1", "T2"]
    np.testing.assert_array_equal(counts, [[1, 0]])


def test_row_sums_equal_session_lengths_with_oov() -> None:
    sequences = [[1, 1, 4, 2], [5, 5], [2]]
    vectorizer = EventCountVectorizer().fit([[1, 2]])

    counts = vectorizer.transform(sequences)

    np.testing.assert_array_equal(np.asarray(counts.sum(axis=1)).ravel(), [4, 2, 1])


def test_accepts_a_polars_series() -> None:
    series = pl.Series([[3, 1], [1]], dtype=pl.List(pl.UInt32))

    counts = EventCountVectorizer().fit(series).transform(series).toarray()

    np.testing.assert_array_equal(counts, [[1, 1, 0], [1, 0, 0]])


def test_empty_vocabulary_counts_everything_as_oov() -> None:
    vectorizer = EventCountVectorizer().fit([[]])

    np.testing.assert_array_equal(vectorizer.transform([[5, 6]]).toarray(), [[2]])


def test_tfidf_weighs_rare_templates_more() -> None:
    sequences = [[1], [1], [1, 2]]  # template 1 is in all 3 sessions, template 2 in one
    pipeline = Pipeline(
        [("counts", EventCountVectorizer(oov=False)), ("weight", make_weighting("tfidf"))]
    )

    weighted = pipeline.fit(sequences).transform([[1, 2]]).toarray()

    # idf = ln((1 + N) / (1 + df)) + 1 with N = 3
    np.testing.assert_allclose(weighted, [[math.log(4 / 4) + 1, math.log(4 / 2) + 1]])


def test_no_weighting_is_the_identity() -> None:
    counts = EventCountVectorizer().fit([[1, 2]]).transform([[1, 2, 2]])

    np.testing.assert_array_equal(
        make_weighting("none").fit_transform(counts).toarray(), counts.toarray()
    )


@pytest.mark.filterwarnings("error")  # no division by a zero spread
def test_standard_weighting_divides_by_the_training_spread_and_keeps_constant_columns() -> None:
    train = np.array([[1.0, 10.0, 0.0], [3.0, 30.0, 0.0]])  # spreads 1, 10 and 0

    weighting = make_weighting("standard").fit(train)

    np.testing.assert_allclose(weighting.weights_, [1.0, 0.1, 1.0])
    np.testing.assert_allclose(
        weighting.transform(sparse.csr_matrix([[2.0, 20.0, 5.0]])), [[2.0, 2.0, 5.0]]
    )


def test_unknown_weighting_raises() -> None:
    with pytest.raises(ValueError, match="unknown weighting"):
        make_weighting("bm25")  # type: ignore[arg-type]


def test_a_column_counts_as_varying_by_at_least_its_least_spread() -> None:
    train = np.array([[0.0, 0.3, 7.0, 1.0], [10.0, 0.5, 7.0, 1.0]])  # spreads 5, 0.1, 0 and 0

    fitted = make_weighting("standard", [2.0, 2.0, 2.0, 0.0]).fit(train)

    # The first varies by more; the second and third by less; the last never, with no least.
    np.testing.assert_allclose(fitted.weights_, [1 / 5, 1 / 2, 1 / 2, 1.0])


def test_least_spreads_need_one_per_column_and_the_standard_weighting() -> None:
    with pytest.raises(ValueError, match="3 least spreads for 2 columns"):
        make_weighting("standard", [1.0, 1.0, 1.0]).fit(np.ones((4, 2)))
    with pytest.raises(ValueError, match="standard weighting, not 'tfidf'"):
        make_weighting("tfidf", [1.0])


@pytest.fixture
def sessions() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "session_id": ["blk_a", "blk_b", "blk_c", "blk_d"],
            "template_ids": [[1, 2], [1, 1, 3], [2, 9], [1]],  # 9 appears only in test
            "is_anomaly": [False, True, True, False],
            "split": ["train", "train", "test", "val"],
        },
        schema_overrides={"template_ids": pl.List(pl.UInt32), "split": SPLITS},
    )


def test_vocabulary_comes_from_the_train_split_only(sessions: pl.DataFrame) -> None:
    features, names = featurize_sessions(sessions)

    assert names == ["T1", "T2", "T3", OOV]
    assert features.columns == ["session_id", "split", "is_anomaly", *names]
    assert features.row(2, named=True) == {
        "session_id": "blk_c",
        "split": "test",
        "is_anomaly": True,
        "T1": 0,
        "T2": 1,
        "T3": 0,
        OOV: 1,  # template 9 was never seen in training
    }


def test_oov_summary(sessions: pl.DataFrame) -> None:
    features, _ = featurize_sessions(sessions)

    assert oov_summary(features) == {
        "train": {"sessions": 2, "with_oov": 0, "anomalous_with_oov": 0},
        "val": {"sessions": 1, "with_oov": 0, "anomalous_with_oov": 0},
        "test": {"sessions": 1, "with_oov": 1, "anomalous_with_oov": 1},
    }


def test_featurize_hdfs_and_load_split(sessions: pl.DataFrame, tmp_path: Path) -> None:
    sessions.write_parquet(tmp_path / "sessions.parquet")

    summary = featurize_hdfs(tmp_path / "sessions.parquet", tmp_path / "out")
    x_train, y_train = load_split(tmp_path / "out" / "features.parquet", "train")
    x_normal, y_normal = load_split(
        tmp_path / "out" / "features.parquet", "train", normal_only=True
    )

    assert summary["features"] == 4
    assert json.loads((tmp_path / "out" / "feature_vocab.json").read_text()) == [
        "T1",
        "T2",
        "T3",
        OOV,
    ]
    np.testing.assert_array_equal(x_train, [[1, 1, 0, 0], [2, 0, 1, 0]])
    assert y_train.tolist() == [False, True]
    np.testing.assert_array_equal(x_normal, [[1, 1, 0, 0]])
    assert y_normal.tolist() == [False]
