"""Tests for the baseline anomaly models, on synthetic data with a known answer."""

from __future__ import annotations

import numpy as np
import pytest
from scipy import stats

from logad.models import (
    IsolationForestScorer,
    LogisticRegressionReference,
    PCAResidual,
    default_models,
    q_statistic,
)

C_ALPHA = 3.2905


@pytest.fixture
def rng() -> np.random.Generator:
    return np.random.default_rng(42)


def _plane_data(rng: np.random.Generator, n: int) -> np.ndarray:
    """Points near a 2-D plane inside 6-D space: two strong directions plus small noise."""
    basis = np.array([[1, 1, 0, 0, 1, 0], [0, 1, 1, 1, 0, 0]], dtype=float)
    points = rng.normal(size=(n, 2)) * 5 @ basis + rng.normal(scale=0.1, size=(n, 6))
    return np.asarray(points, dtype=np.float64)


# ---------------------------------------------------------------- Q-statistic


def test_q_statistic_matches_the_closed_form_for_equal_eigenvalues() -> None:
    # m equal eigenvalues lam: h0 = 1/3 and Q = m lam (c sqrt(2 / (9 m)) + 1 - 2 / (9 m))^3.
    # For m = 2, lam = 1: Q = 2 (c / 3 + 8 / 9)^3.
    assert q_statistic([1.0, 1.0], C_ALPHA) == pytest.approx(2 * (C_ALPHA / 3 + 8 / 9) ** 3)


def test_q_statistic_without_residual_variance_is_zero() -> None:
    assert q_statistic([0.0, 0.0], C_ALPHA) == 0.0


def test_q_statistic_falls_back_to_box_for_very_spread_eigenvalues() -> None:
    lam = np.array([1.0] + [0.01] * 1000)  # h0 < 0: Jackson-Mudholkar does not apply
    phi1, phi2 = lam.sum(), (lam**2).sum()

    expected = phi2 / phi1 * stats.chi2.ppf(stats.norm.cdf(C_ALPHA), phi1**2 / phi2)
    assert q_statistic(lam, C_ALPHA) == pytest.approx(expected)


# ---------------------------------------------------------------- PCA


def test_pca_finds_the_normal_subspace(rng: np.random.Generator) -> None:
    model = PCAResidual(weighting="none").fit(_plane_data(rng, 5_000))

    assert model.n_components_ == 2


def test_pca_scores_points_off_the_plane_higher(rng: np.random.Generator) -> None:
    model = PCAResidual(weighting="none").fit(_plane_data(rng, 5_000))
    normal = _plane_data(rng, 1_000)
    off_plane = _plane_data(rng, 50) + np.array([0, 0, 0, 0, 0, 3.0])  # leave the plane

    assert model.score(off_plane).min() > np.quantile(model.score(normal), 0.99)


def test_pca_q_threshold_flags_about_0_1_percent_of_normal_data(rng: np.random.Generator) -> None:
    model = PCAResidual(weighting="none").fit(_plane_data(rng, 20_000))
    assert model.default_threshold is not None

    flagged = (model.score(_plane_data(rng, 20_000)) > model.default_threshold).mean()

    assert flagged < 0.005  # target is 1 - Phi(3.29) = 0.05 %; allow sampling noise


def test_pca_default_pipeline_works_on_counts(rng: np.random.Generator) -> None:
    counts = rng.poisson(lam=[5, 3, 3, 1, 0.2], size=(2_000, 5)).astype(float)

    scores = PCAResidual().fit(counts).score(counts)  # TF-IDF weighting by default

    assert scores.shape == (2_000,)
    assert np.all(scores >= 0)


# ---------------------------------------------------------------- Isolation Forest


def test_iforest_isolates_far_points(rng: np.random.Generator) -> None:
    model = IsolationForestScorer().fit(rng.normal(size=(5_000, 4)))
    normal = model.score(rng.normal(size=(500, 4)))
    far = model.score(rng.normal(size=(20, 4)) + 8)

    assert far.min() > np.quantile(normal, 0.99)
    assert model.default_threshold is not None
    assert (far > model.default_threshold).all()


def test_iforest_trees_see_every_training_session_by_default(rng: np.random.Generator) -> None:
    # A 256-session sub-sample misses HDFS's rare normal patterns (val AP 0.13 vs 0.68).
    x = rng.normal(size=(3_000, 3))

    model = IsolationForestScorer(n_estimators=5).fit(x)

    assert model._forest.max_samples_ == 3_000


def test_iforest_is_reproducible(rng: np.random.Generator) -> None:
    x = rng.normal(size=(1_000, 3))

    first = IsolationForestScorer(random_state=7).fit(x).score(x)
    second = IsolationForestScorer(random_state=7).fit(x).score(x)

    np.testing.assert_array_equal(first, second)


# ---------------------------------------------------------------- supervised reference


def test_reference_learns_from_labels(rng: np.random.Generator) -> None:
    x = rng.poisson(lam=3, size=(2_000, 4)).astype(float)
    y = x[:, 0] > 5  # anomalies have a lot of template 0

    scores = LogisticRegressionReference().fit(x, y).score(x)

    assert scores[y].mean() > 0.8
    assert scores[~y].mean() < 0.2


def test_reference_refuses_to_train_without_labels() -> None:
    with pytest.raises(ValueError, match="needs labels"):
        LogisticRegressionReference().fit(np.ones((4, 2)))


# ---------------------------------------------------------------- registry


def test_default_models_and_their_params() -> None:
    models = default_models()

    assert [m.name for m in models] == ["pca", "iforest", "logreg_reference"]
    assert [m.supervised for m in models] == [False, False, True]
    assert models[0].params() == {"variance": 0.95, "c_alpha": C_ALPHA, "weighting": "tfidf"}


def test_settings_configure_each_model_and_keep_the_rest_default() -> None:
    models = default_models({"iforest": {"n_estimators": 7}})

    assert models[1].params()["n_estimators"] == 7
    assert models[1].params()["max_samples"] == 1.0  # not given: default
    assert models[0].params() == default_models()[0].params()


def test_a_typo_in_the_settings_fails_loudly() -> None:
    with pytest.raises(ValueError, match="unknown models"):
        default_models({"isolation_forest": {"n_estimators": 7}})
    with pytest.raises(TypeError, match="n_estimator"):
        default_models({"iforest": {"n_estimator": 7}})
