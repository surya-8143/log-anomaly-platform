"""Anomaly models. Every model scores sessions so that higher = more anomalous."""

from __future__ import annotations

from logad.models.base import AnomalyScorer
from logad.models.iforest import IsolationForestScorer
from logad.models.logreg import LogisticRegressionReference
from logad.models.pca import PCAResidual, q_statistic

__all__ = [
    "AnomalyScorer",
    "IsolationForestScorer",
    "LogisticRegressionReference",
    "PCAResidual",
    "default_models",
    "q_statistic",
]


def default_models() -> list[AnomalyScorer]:
    """The Phase 1 baselines: two unsupervised models and the supervised reference."""
    return [PCAResidual(), IsolationForestScorer(), LogisticRegressionReference()]
