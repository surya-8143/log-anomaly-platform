"""The interface every anomaly model implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar, Self

import numpy as np
import numpy.typing as npt
from scipy import sparse

Matrix = npt.NDArray[np.float64]
Labels = npt.NDArray[np.bool_]


def dense(x: Any) -> Matrix:
    """A dense float64 array, from a NumPy array or a SciPy sparse matrix."""
    if sparse.issparse(x):
        return np.asarray(x.toarray(), dtype=np.float64)
    return np.asarray(x, dtype=np.float64)


class AnomalyScorer(ABC):
    """Fit on sessions, then give each session an anomaly score: **higher = more anomalous**.

    Unsupervised models are fitted on normal sessions only and ignore ``y``.
    """

    name: ClassVar[str]  # short id: file names, score columns
    title: ClassVar[str]  # for reports
    supervised: ClassVar[bool] = False

    #: The threshold the method itself suggests (score units), or None, and its name.
    #: The evaluation reports it next to the threshold chosen on validation.
    default_threshold: float | None = None
    default_rule: ClassVar[str | None] = None

    @abstractmethod
    def fit(self, x: Matrix, y: Labels | None = None) -> Self: ...

    @abstractmethod
    def score(self, x: Matrix) -> Matrix:
        """One score per row of ``x``."""

    def params(self) -> dict[str, object]:
        """Hyperparameters, for experiment tracking (Task 1.7)."""
        fitted = {"default_threshold"}  # set by fit(), not a hyperparameter
        return {
            k: v
            for k, v in vars(self).items()
            if not k.startswith("_") and not k.endswith("_") and k not in fitted
        }
