"""Turn template-ID sequences into fixed-size feature rows for the classic models.

The **event-count matrix** (He et al., "Experience Report: System Log Analysis
for Anomaly Detection", ISSRE 2016) has one row per session and one column per
template, holding how often that template occurs in the session.

- The vocabulary (which templates get a column) is fitted on the training
  period only. Templates first seen later are counted in one extra ``OOV``
  column: "this session did something never seen in training".
- TF-IDF weighting is optional and belongs to the model pipeline (see
  :func:`make_weighting`), so it is always fitted on the model's own training data.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Literal, Self

import numpy as np
import numpy.typing as npt
import polars as pl
from scipy import sparse
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.feature_extraction.text import TfidfTransformer
from sklearn.preprocessing import FunctionTransformer

from logad.files import write_json
from logad.schemas import FEATURES, validated

OOV = "OOV"
Sequences = pl.Series | Sequence[Sequence[int]]


def _as_series(sequences: Sequences) -> pl.Series:
    if isinstance(sequences, pl.Series):
        return sequences
    return pl.Series("template_ids", [list(s) for s in sequences], dtype=pl.List(pl.UInt32))


class EventCountVectorizer(TransformerMixin, BaseEstimator):  # type: ignore[misc]
    """Template-ID sequences -> sparse count matrix (sessions x templates [+ OOV]).

    A scikit-learn transformer, so it fits inside a ``Pipeline``.
    """

    def __init__(self, oov: bool = True) -> None:
        self.oov = oov

    def fit(self, sequences: Sequences, y: object = None) -> Self:
        series = _as_series(sequences)
        self.template_ids_: npt.NDArray[np.uint32] = np.sort(
            series.explode().drop_nulls().unique().to_numpy().astype(np.uint32)
        )
        return self

    @property
    def feature_names(self) -> list[str]:
        names = [f"T{t}" for t in self.template_ids_]
        return [*names, OOV] if self.oov else names

    def transform(self, sequences: Sequences) -> sparse.csr_matrix:
        series = _as_series(sequences)
        n_rows, n_known = len(series), len(self.template_ids_)
        lengths = series.list.len().fill_null(0).to_numpy()
        flat = series.explode().drop_nulls().to_numpy().astype(np.uint32)
        rows = np.repeat(np.arange(n_rows), lengths)

        # Column of each occurrence: its position in the sorted vocabulary, or OOV.
        position = np.searchsorted(self.template_ids_, flat)
        if n_known:
            in_range = np.minimum(position, n_known - 1)
            known = (position < n_known) & (self.template_ids_[in_range] == flat)
        else:
            known = np.zeros(len(flat), dtype=bool)
        if self.oov:
            cols = np.where(known, position, n_known)
        else:
            rows, cols = rows[known], position[known]

        n_cols = n_known + 1 if self.oov else n_known
        ones = np.ones(len(rows), dtype=np.float64)
        # COO -> CSR sums duplicate (row, col) pairs: exactly the counts.
        return sparse.coo_matrix((ones, (rows, cols)), shape=(n_rows, n_cols)).tocsr()


Weighting = Literal["none", "tfidf", "standard"]


class UnitVariance(TransformerMixin, BaseEstimator):  # type: ignore[misc]
    """Divides each column by its standard deviation in the training rows.

    For features in different units (line counts, milliseconds), so that each
    weighs by how unusual a value is, not by its size. A column that never varied
    in training keeps weight 1: any value it takes later is new, in its own units.
    Centring is left to the model.

    ``least_spread`` gives each column the smallest spread it is measured with, in its own
    units (0: none). Without it, a column that hardly varies weighs so much that a
    change nobody would notice looks like a large one (ADR 0095).
    """

    def __init__(self, least_spread: Sequence[float] | None = None) -> None:
        self.least_spread = least_spread

    def fit(self, x: npt.ArrayLike | sparse.spmatrix, y: object = None) -> Self:
        rows = _dense(x)
        spread = rows.std(axis=0)
        if self.least_spread is not None:
            least = np.asarray(self.least_spread, dtype=np.float64)
            if least.shape != spread.shape:
                raise ValueError(f"{least.size} least spreads for {spread.size} columns")
            spread = np.maximum(spread, least)
        ones = np.ones_like(spread)
        self.weights_: npt.NDArray[np.float64] = np.divide(
            ones, spread, out=ones.copy(), where=spread > 0
        )
        return self

    def transform(self, x: npt.ArrayLike | sparse.spmatrix) -> npt.NDArray[np.float64]:
        return _dense(x) * self.weights_


def _dense(x: npt.ArrayLike | sparse.spmatrix) -> npt.NDArray[np.float64]:
    """As ``logad.models.base.dense``, which this module cannot import (a cycle)."""
    if sparse.issparse(x):
        return np.asarray(x.toarray(), dtype=np.float64)  # type: ignore[union-attr]
    return np.asarray(x, dtype=np.float64)


def make_weighting(
    weighting: Weighting, least_spread: Sequence[float] | None = None
) -> TransformerMixin:
    """The weighting step of a model pipeline.

    - ``tfidf`` multiplies each count by ``ln((1 + N) / (1 + df)) + 1``, where df is
      the number of training sessions that contain the template: common events
      weigh less, rare ones more. No row normalisation, so session size still counts.
    - ``standard`` divides each column by its spread in training (:class:`UnitVariance`),
      or by its ``least_spread``, if that is larger.
    """
    if least_spread is not None and weighting != "standard":
        raise ValueError(f"least_spread is for the standard weighting, not {weighting!r}")
    if weighting == "tfidf":
        return TfidfTransformer(norm=None, smooth_idf=True)
    if weighting == "standard":
        return UnitVariance(least_spread)
    if weighting == "none":
        return FunctionTransformer(None, accept_sparse=True)  # identity
    raise ValueError(f"unknown weighting: {weighting!r}")


def featurize_sessions(
    sessions: pl.DataFrame, *, oov: bool = True
) -> tuple[pl.DataFrame, list[str]]:
    """Count matrix for every session, with the vocabulary fitted on the train split.

    Labels are not used: the vocabulary is "every template seen during the
    training period", which a production system would also know.
    """
    train = sessions.filter(pl.col("split") == "train")["template_ids"]
    vectorizer = EventCountVectorizer(oov=oov).fit(train)
    counts = vectorizer.transform(sessions["template_ids"]).astype(np.uint32).toarray()
    names = vectorizer.feature_names
    features = pl.concat(
        [
            sessions.select("session_id", "split", "is_anomaly"),
            pl.DataFrame(counts, schema=dict.fromkeys(names, pl.UInt32), orient="row"),
        ],
        how="horizontal",
    )
    return features, names


def oov_summary(features: pl.DataFrame) -> dict[str, dict[str, float | int]]:
    """Per split: sessions with a template never seen in training, and how many are anomalies."""
    if OOV not in features.columns:
        return {}
    summary = (
        features.group_by("split")
        .agg(
            sessions=pl.len(),
            with_oov=(pl.col(OOV) > 0).sum(),
            anomalous_with_oov=((pl.col(OOV) > 0) & pl.col("is_anomaly")).sum(),
        )
        .sort("split")
    )
    return {row.pop("split"): row for row in summary.to_dicts()}


def featurize_hdfs(sessions_path: Path, out_dir: Path, *, oov: bool = True) -> dict[str, object]:
    """sessions.parquet -> features.parquet + feature_vocab.json. Returns a summary."""
    features, names = featurize_sessions(pl.read_parquet(sessions_path), oov=oov)
    validated(FEATURES, features)
    out_dir.mkdir(parents=True, exist_ok=True)
    features.write_parquet(out_dir / "features.parquet", compression="zstd")
    write_json(out_dir / "feature_vocab.json", names)
    summary: dict[str, object] = {"features": len(names), "oov": oov_summary(features)}
    write_json(out_dir / "feature_stats.json", summary)
    return summary


META_COLUMNS = ("session_id", "split", "is_anomaly")


def feature_matrix(
    frame: pl.DataFrame,
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.bool_]]:
    """(X, y) from rows of features.parquet: every non-meta column is a feature."""
    columns = [c for c in frame.columns if c not in META_COLUMNS]
    return frame.select(columns).to_numpy().astype(np.float64), frame["is_anomaly"].to_numpy()


def load_split(
    features_path: Path, split: str, *, normal_only: bool = False
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.bool_]]:
    """(X, y) for one split, as the models consume them. ``normal_only`` keeps y == False rows."""
    frame = pl.read_parquet(features_path).filter(pl.col("split") == split)
    if normal_only:
        frame = frame.filter(~pl.col("is_anomaly"))
    return feature_matrix(frame)
