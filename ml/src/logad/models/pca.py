"""PCA residual anomaly detection (Xu et al., SOSP 2009; He et al., ISSRE 2016).

1. Weight the counts (TF-IDF) and centre them.
2. PCA on normal sessions: the top-k components (explaining ``variance`` of the
   data) span the "normal subspace".
3. Score = squared prediction error (SPE): the squared length of the part of a
   session that the normal subspace cannot explain.
4. Label-free threshold = the Q-statistic (Jackson & Mudholkar, 1979), the SPE
   that normal data exceeds with probability ~ 1 - Phi(c_alpha).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Self

import numpy as np
import numpy.typing as npt
from scipy import stats
from sklearn.decomposition import PCA

from logad.features import Weighting, make_weighting
from logad.models.base import AnomalyScorer, Labels, Matrix, dense


def q_statistic(residual_eigenvalues: npt.ArrayLike, c_alpha: float) -> float:
    """SPE threshold from the eigenvalues of the residual (discarded) components.

    Jackson & Mudholkar (1979). With phi_i = sum(lambda_j ** i) over the
    residual components and h0 = 1 - 2 phi1 phi3 / (3 phi2^2):

        Q = phi1 * (c_alpha sqrt(2 phi2 h0^2) / phi1 + 1 + phi2 h0 (h0 - 1) / phi1^2) ** (1 / h0)

    When the eigenvalues are so spread out that h0 <= 0, the formula breaks down
    and Box's (1954) approximation SPE ~ g * chi2(h) is used instead.
    """
    lam = np.clip(np.asarray(residual_eigenvalues, dtype=np.float64), 0.0, None)
    phi1, phi2, phi3 = (float(np.sum(lam**i)) for i in (1, 2, 3))
    if phi1 <= 0.0 or phi2 <= 0.0:
        return 0.0  # no residual variance at all: any residual is unusual
    h0 = 1.0 - 2.0 * phi1 * phi3 / (3.0 * phi2**2)
    if h0 > 0.0:
        inner = (
            c_alpha * np.sqrt(2.0 * phi2 * h0**2) / phi1 + 1.0 + phi2 * h0 * (h0 - 1.0) / phi1**2
        )
        return float(phi1 * inner ** (1.0 / h0))
    g, h = phi2 / phi1, phi1**2 / phi2
    return float(g * stats.chi2.ppf(stats.norm.cdf(c_alpha), h))


@dataclass(frozen=True)
class Surcharge:
    """What a row scores on top of its residual when one of its features is 0 (``zero``),
    or above 0 (``positive``). It states a rule the residual cannot learn from normal
    data, such as "a minute without a line is never normal" (ADR 0095)."""

    feature: str
    when: Literal["zero", "positive"]
    amount: float

    def on(self, x: Matrix, features: Sequence[str]) -> Matrix:
        """The surcharge of each row of ``x``, whose columns are ``features``."""
        value = x[:, features.index(self.feature)]
        applies = value == 0.0 if self.when == "zero" else value > 0.0
        return np.where(applies, self.amount, 0.0)


class PCAResidual(AnomalyScorer):
    name = "pca"
    title = "PCA residual"
    default_rule = "Q-statistic at 99.95 %"

    def __init__(
        self,
        variance: float = 0.95,
        c_alpha: float = 3.2905,
        weighting: Weighting = "tfidf",
        least_spread: Sequence[float] | None = None,
    ) -> None:
        self.variance = variance  # share of variance the normal subspace must explain
        # Normal deviate. 3.2905 (loglizer's default) is the 99.95th percentile:
        # 0.05 % false alarms if the residuals were Gaussian.
        self.c_alpha = c_alpha
        self.weighting = weighting
        self._least_spread = least_spread  # per column of one data set: not a setting to track

    def fit(self, x: Matrix, y: Labels | None = None) -> Self:
        self._weight = make_weighting(self.weighting, self._least_spread).fit(x)
        z = dense(self._weight.transform(x))
        self._pca = PCA(svd_solver="full").fit(z)

        cumulative = np.cumsum(self._pca.explained_variance_ratio_)
        k = int(np.searchsorted(cumulative, self.variance) + 1)
        self.n_components_ = min(k, z.shape[1] - 1)  # keep at least one residual direction
        self._normal_axes = self._pca.components_[: self.n_components_]
        self.default_threshold = q_statistic(
            self._pca.explained_variance_[self.n_components_ :], self.c_alpha
        )
        return self

    def residual_parts(self) -> tuple[Matrix | None, Matrix, Matrix]:
        """What ``score`` computes with, to rebuild it elsewhere (the ONNX export).

        ``(weights, mean, axes)``: score(x) = |c - (c @ axes.T) @ axes|^2 with
        c = x * weights - mean (``weights`` is None with no weighting).
        """
        # TF-IDF's idf_, or UnitVariance's weights_; the identity weighting has neither.
        weights = getattr(self._weight, "idf_", getattr(self._weight, "weights_", None))
        return (
            None if weights is None else np.asarray(weights, dtype=np.float64),
            np.asarray(self._pca.mean_, dtype=np.float64),
            np.asarray(self._normal_axes, dtype=np.float64),
        )

    def score(self, x: Matrix) -> Matrix:
        z = dense(self._weight.transform(x)) - self._pca.mean_
        residual = z - (z @ self._normal_axes.T) @ self._normal_axes
        return np.asarray(
            np.einsum("ij,ij->i", residual, residual), dtype=np.float64
        )  # |r|^2 per row
