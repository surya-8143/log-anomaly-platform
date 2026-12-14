"""Anomaly models. Every model scores sessions so that higher = more anomalous."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from logad.models.base import AnomalyScorer
from logad.models.iforest import IsolationForestScorer
from logad.models.logreg import LogisticRegressionReference
from logad.models.pca import PCAResidual, q_statistic

__all__ = [
    "MODELS",
    "AnomalyScorer",
    "IsolationForestScorer",
    "LogisticRegressionReference",
    "PCAResidual",
    "default_models",
    "q_statistic",
]

#: The Phase 1 baselines, in report order: two unsupervised models and the supervised reference.
MODELS: dict[str, type[AnomalyScorer]] = {
    "pca": PCAResidual,
    "iforest": IsolationForestScorer,
    "logreg_reference": LogisticRegressionReference,
}


def default_models(settings: Mapping[str, Mapping[str, Any]] | None = None) -> list[AnomalyScorer]:
    """One instance of every model in ``MODELS``.

    ``settings`` maps a model name to its constructor arguments: the ``models``
    section of params.yaml. A model without settings uses its defaults. An unknown
    model name or argument raises, so a typo in params.yaml cannot pass silently.
    """
    settings = settings or {}
    unknown = sorted(set(settings) - set(MODELS))
    if unknown:
        raise ValueError(f"unknown models in settings: {unknown}; known: {sorted(MODELS)}")
    return [cls(**settings.get(name, {})) for name, cls in MODELS.items()]
