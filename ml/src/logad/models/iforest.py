"""Isolation Forest (Liu, Ting & Zhou, ICDM 2008).

Random trees split the data at random values; points that are isolated after few
splits are unusual. Fitted on normal sessions only.

The paper's sub-sample of 256 sessions per tree is far too small for HDFS: the
333,879 normal training sessions hold only 207 distinct count vectors, many of
them rare, so a small sample misses them and they then look anomalous. Each tree
therefore sees every normal training session (validation AP 0.13 -> 0.68; see
docs/results/hdfs-baselines.md). Weighting does not matter here: a tree splits
one column at a uniform random value, so rescaling a column changes nothing.
"""

from __future__ import annotations

from typing import Self

import numpy as np
from sklearn.ensemble import IsolationForest

from logad.features import Weighting, make_weighting
from logad.models.base import AnomalyScorer, Labels, Matrix, dense


class IsolationForestScorer(AnomalyScorer):
    name = "iforest"
    title = "Isolation Forest"
    default_rule = "anomaly score 0.5 (the paper's rule)"

    def __init__(
        self,
        n_estimators: int = 300,
        max_samples: int | float = 1.0,
        weighting: Weighting = "none",
        random_state: int = 0,
    ) -> None:
        self.n_estimators = n_estimators  # number of trees; 300 makes AP stable across seeds
        self.max_samples = max_samples  # sessions per tree: an int, or a float share of all
        self.weighting = weighting
        self.random_state = random_state

    def fit(self, x: Matrix, y: Labels | None = None) -> Self:
        self._weight = make_weighting(self.weighting).fit(x)
        self._forest = IsolationForest(
            n_estimators=self.n_estimators,
            max_samples=self.max_samples,
            contamination="auto",
            random_state=self.random_state,
            n_jobs=-1,
        ).fit(dense(self._weight.transform(x)))
        # scikit-learn calls a point an outlier when score_samples < offset_ (-0.5 for "auto").
        self.default_threshold = float(-self._forest.offset_)
        return self

    def score(self, x: Matrix) -> Matrix:
        # score_samples is high for normal points; flip it so that higher = more anomalous.
        normality = self._forest.score_samples(dense(self._weight.transform(x)))
        return -np.asarray(normality, dtype=np.float64)
