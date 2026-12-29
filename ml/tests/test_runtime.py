"""Tests for running exported models with ONNX Runtime (the PCA graph is built with onnx)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

onnx = pytest.importorskip("onnx")

from onnx import TensorProto, helper  # noqa: E402 (after the onnx check)

from logad.export import pca_graph  # noqa: E402
from logad.features import EventCountVectorizer  # noqa: E402
from logad.models.pca import PCAResidual, Surcharge  # noqa: E402
from logad.runtime import DeepLogRuntime, PCARuntime, load_detector  # noqa: E402

FEATURES = ["T1", "T2", "T5", "T9", "OOV"]


def _counts(rng: np.random.Generator, n: int) -> np.ndarray:
    base = rng.poisson([3, 3, 2, 1, 0], size=(n, 5)).astype(np.float64)
    base[:, 1] += base[:, 0]  # correlated columns: a real "normal subspace"
    return base


@pytest.fixture(params=["tfidf", "none"])
def pca_file(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[PCAResidual, Path]:
    rng = np.random.default_rng(0)
    model = PCAResidual(variance=0.8, weighting=request.param).fit(_counts(rng, 300))
    path = tmp_path / "pca.onnx"
    onnx.save(pca_graph(model, FEATURES), path)
    return model, path


def test_onnx_pca_scores_like_the_original(pca_file: tuple[PCAResidual, Path]) -> None:
    model, path = pca_file
    x = _counts(np.random.default_rng(1), 500)
    x[:5, 3] += 20  # some clear outliers

    got = PCARuntime(path).score_counts(x)

    np.testing.assert_allclose(got, model.score(x), rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize(
    "rules",
    [
        [Surcharge("T5", "zero", 7.5)],
        [Surcharge("T9", "positive", 2.25)],
        [Surcharge("T5", "zero", 7.5), Surcharge("T9", "positive", 2.25)],
        [
            Surcharge("T9", "positive", 2.25),
            Surcharge("T5", "zero", 7.5),
            Surcharge("T1", "zero", 1),
        ],
    ],
    ids=["zero", "positive", "both", "three"],
)
def test_surcharges_raise_the_rows_they_name(tmp_path: Path, rules: list[Surcharge]) -> None:
    """The shop's models raise the score of a minute without a line, or with one never
    seen in training (ADR 0095)."""
    model = PCAResidual(variance=0.8, weighting="none").fit(_counts(np.random.default_rng(0), 300))
    onnx.save(pca_graph(model, FEATURES, surcharges=rules), tmp_path / "pca.onnx")
    x = _counts(np.random.default_rng(1), 200)
    x[0], x[1], x[2] = 0.0, 1.0, 1e-300  # all zero; none zero; not quite zero
    expected = model.score(x)
    for rule in rules:
        applies = x[:, FEATURES.index(rule.feature)] == 0.0
        if rule.when == "positive":
            applies = ~applies
        assert 5 < applies.sum() < 195
        expected[applies] += rule.amount

    got = PCARuntime(tmp_path / "pca.onnx").score_counts(x)

    np.testing.assert_allclose(got, expected, rtol=1e-12)


def test_the_file_carries_its_features_and_threshold(pca_file: tuple[PCAResidual, Path]) -> None:
    model, path = pca_file

    runtime = PCARuntime(path)

    assert runtime.features == FEATURES
    assert runtime.default_threshold == pytest.approx(model.default_threshold)


def test_counts_match_the_training_vectorizer(pca_file: tuple[PCAResidual, Path]) -> None:
    _, path = pca_file
    vectorizer = EventCountVectorizer(oov=True).fit([[1, 2, 5, 9]])
    sessions = [[1, 1, 2], [9, 7, 7, 5], [], [3]]  # 7 and 3 were never seen: OOV

    counts = PCARuntime(path).counts(sessions)

    assert vectorizer.feature_names == FEATURES
    np.testing.assert_array_equal(counts, vectorizer.transform(sessions).toarray())


def test_without_an_oov_column_unknown_templates_are_dropped(tmp_path: Path) -> None:
    names = ["T1", "T2", "T5"]
    rng = np.random.default_rng(0)
    model = PCAResidual(variance=0.8).fit(rng.poisson(2, size=(100, 3)).astype(np.float64))
    onnx.save(pca_graph(model, names), tmp_path / "pca.onnx")

    counts = PCARuntime(tmp_path / "pca.onnx").counts([[1, 7, 5, 5]])

    assert counts.tolist() == [[1.0, 0.0, 2.0]]


def test_feature_names_must_match_the_model() -> None:
    model = PCAResidual().fit(_counts(np.random.default_rng(0), 50))

    with pytest.raises(ValueError, match="features"):
        pca_graph(model, FEATURES[:3])


def test_a_model_file_of_another_kind_is_refused(pca_file: tuple[PCAResidual, Path]) -> None:
    _, path = pca_file

    with pytest.raises(ValueError, match="not deeplog"):
        DeepLogRuntime(path)


def test_an_onnx_file_without_logad_metadata_is_refused(tmp_path: Path) -> None:
    graph = helper.make_graph(
        [helper.make_node("Identity", ["x"], ["y"])],
        "plain",
        [helper.make_tensor_value_info("x", TensorProto.DOUBLE, [1])],
        [helper.make_tensor_value_info("y", TensorProto.DOUBLE, [1])],
    )
    onnx.save(
        helper.make_model(graph, opset_imports=[helper.make_opsetid("", 20)], ir_version=10),
        tmp_path / "plain.onnx",
    )

    with pytest.raises(ValueError, match="not a logad model"):
        PCARuntime(tmp_path / "plain.onnx")


def test_load_detector_picks_the_runtime_from_the_metadata(
    pca_file: tuple[PCAResidual, Path],
) -> None:
    model, path = pca_file

    detector = load_detector(path)

    assert isinstance(detector, PCARuntime)
    assert detector.default_threshold == pytest.approx(model.default_threshold)


def test_load_detector_refuses_an_unknown_model_kind(
    pca_file: tuple[PCAResidual, Path], tmp_path: Path
) -> None:
    _, path = pca_file
    proto = onnx.load(path)
    for prop in proto.metadata_props:
        if prop.key == "logad.model":
            prop.value = "mystery"
    onnx.save(proto, tmp_path / "mystery.onnx")

    with pytest.raises(ValueError, match="mystery"):
        load_detector(tmp_path / "mystery.onnx")


# What is set when Python looks for ONNX Runtime, in a process of its own.
AT_LOADING = """
import os, sys
class Watch:
    def find_spec(self, name, path=None, target=None):
        if name == "onnxruntime":
            print(os.environ.get("ORT_DISABLE_TELEMETRY"))
sys.meta_path.insert(0, Watch())
import logad.runtime
"""


def test_onnx_runtime_does_not_report_its_usage() -> None:
    """It would tell Microsoft, unless this is set before it is loaded (ADR 0006)."""
    clean = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    ran = subprocess.run(  # noqa: S603 (this Python; the code above)
        [sys.executable, "-c", AT_LOADING], env=clean, capture_output=True, text=True, check=True
    )
    assert ran.stdout.split() == ["1"]
