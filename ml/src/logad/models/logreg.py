"""Supervised logistic regression: a REFERENCE UPPER BOUND ONLY.

This model is trained with the anomaly labels, which a real system does not
have. It shows how much labels would buy, so the unsupervised models can be
judged against it. It is never registered, deployed or used for alerts.
"""

from __future__ import annotations

from typing import Self

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import FunctionTransformer, StandardScaler

from logad.features import Weighting, make_weighting
from logad.models.base import AnomalyScorer, Labels, Matrix, dense


class LogisticRegressionReference(AnomalyScorer):
    name = "logreg_reference"
    title = "Logistic regression (reference, uses labels)"
    supervised = True
    default_rule = "probability 0.5"
    default_threshold = 0.5

    def __init__(self, alpha: float = 1.0, weighting: Weighting = "tfidf") -> None:
        self.alpha = alpha  # L2 regularisation strength (sklearn >= 1.10; was C = 1 / alpha)
        self.weighting = weighting

    def fit(self, x: Matrix, y: Labels | None = None) -> Self:
        if y is None:
            raise ValueError("the supervised reference needs labels")
        self._pipeline = make_pipeline(
            make_weighting(self.weighting),
            FunctionTransformer(dense, accept_sparse=True),
            StandardScaler(),
            # Anomalies are ~3 % of sessions: weight the classes so both count equally.
            LogisticRegression(alpha=self.alpha, class_weight="balanced", max_iter=2000),
        ).fit(x, y)
        return self

    def score(self, x: Matrix) -> Matrix:
        return np.asarray(self._pipeline.predict_proba(x)[:, 1], dtype=np.float64)
