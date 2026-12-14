"""Tests for the ONNX export, the parity checks and the latency benchmark. Needs ml[train]."""

from __future__ import annotations

import json
from pathlib import Path

import joblib
import numpy as np
import polars as pl
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("onnxscript")

from logad import export, latency  # noqa: E402 (after the PyTorch check)
from logad.deeplog import DeepLogSettings, fit, load, logits_of, save, score_sequences  # noqa: E402
from logad.features import feature_matrix, featurize_sessions  # noqa: E402
from logad.models.iforest import IsolationForestScorer  # noqa: E402
from logad.models.logreg import LogisticRegressionReference  # noqa: E402
from logad.models.pca import PCAResidual  # noqa: E402
from logad.runtime import DeepLogRuntime  # noqa: E402
from logad.schemas import SPLITS  # noqa: E402
from logad.sequences import Vocabulary, stack_windows, training_pairs  # noqa: E402

SMALL = DeepLogSettings(
    window=3, embedding_dim=8, hidden_size=16, num_layers=2, epochs=20, batch_size=64,
    learning_rate=0.02,
)  # fmt: skip
NORMAL = [[1, 2, 3, 4], [1, 2, 2, 3, 4], [1, 2, 3, 5, 4]]


def _sessions() -> pl.DataFrame:
    rows: list[tuple[str, list[int], bool, str]] = []
    for i in range(90):
        rows.append((f"blk_{i}", NORMAL[i % 3], False, "train"))
    rows.append(("blk_99", [1, 7], True, "train"))
    for i, (seq, bad) in enumerate(
        [([1, 2, 3, 4], False), ([1, 3, 2, 4], True), ([1, 2], True), ([1, 2, 2, 3, 4], False)]
    ):
        rows.append((f"blk_{100 + i}", seq, bad, "val"))
        rows.append((f"blk_{200 + i}", seq[::-1] if bad else seq, bad, "test"))
    return pl.DataFrame(
        rows,
        schema={
            "session_id": pl.String,
            "template_ids": pl.List(pl.UInt32),
            "is_anomaly": pl.Boolean,
            "split": SPLITS,
        },
        orient="row",
    ).with_columns(length=pl.col("template_ids").list.len().cast(pl.UInt32))


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """A tiny trained pipeline on disk: sessions, features, pca.joblib and a DeepLog model."""
    root = tmp_path_factory.mktemp("pipeline")
    sessions = _sessions()
    sessions.write_parquet(root / "sessions.parquet")
    features, _ = featurize_sessions(sessions)
    features.write_parquet(root / "features.parquet")
    x, _ = feature_matrix(features.filter((pl.col("split") == "train") & ~pl.col("is_anomaly")))
    joblib.dump(PCAResidual().fit(x), root / "pca.joblib")

    vocab = Vocabulary.from_sequences(NORMAL, end_token=True)
    pairs = training_pairs([vocab.encode(s) for s in NORMAL], [30, 30, 30], SMALL.window, vocab.end)
    model, _ = fit(pairs, vocab, SMALL)
    save(root / "deeplog", model, vocab, SMALL, {"sessions": 90})
    export.export_deeplog(root / "deeplog", root / "onnx" / "deeplog.onnx")
    return {
        "root": root,
        "sessions": root / "sessions.parquet",
        "features": root / "features.parquet",
        "pca": root / "pca.joblib",
        "deeplog": root / "deeplog",
        "deeplog_onnx": root / "onnx" / "deeplog.onnx",
    }


@pytest.fixture(scope="module")
def exported(pipeline: dict[str, Path]) -> dict[str, Path]:
    """The export stage, run once on the tiny pipeline."""
    out = pipeline["root"] / "stage"
    export.export_hdfs(
        pipeline["pca"],
        pipeline["deeplog"],
        pipeline["features"],
        pipeline["sessions"],
        out / "onnx",
        out / "parity.json",
    )
    return {"onnx": out / "onnx", "report": out / "parity.json"}


# ---------------------------------------------------------------- DeepLog export


def test_onnx_deeplog_gives_the_pytorch_logits(pipeline: dict[str, Path]) -> None:
    model, vocab, settings = load(pipeline["deeplog"])
    runtime = DeepLogRuntime(pipeline["deeplog_onnx"])
    rng = np.random.default_rng(0)

    for windows in (1, 7, 300):  # the batch size is free, including a single window
        contexts = rng.integers(0, vocab.size, size=(windows, settings.window))
        np.testing.assert_allclose(
            runtime.logits(contexts), logits_of(model, contexts), atol=1e-5, rtol=1e-5
        )


def test_onnx_deeplog_scores_sessions_like_pytorch(pipeline: dict[str, Path]) -> None:
    model, vocab, settings = load(pipeline["deeplog"])
    runtime = DeepLogRuntime(pipeline["deeplog_onnx"])
    sessions = [[1, 2, 3, 4], [1, 3, 2, 4], [1, 2], [1, 2, 9, 3, 4], [4, 3, 2, 1]]

    assert (
        runtime.score(sessions).tolist()
        == score_sequences(model, vocab, sessions, settings.window).tolist()
    )


def test_the_onnx_file_carries_the_settings(pipeline: dict[str, Path]) -> None:
    runtime = DeepLogRuntime(pipeline["deeplog_onnx"])

    assert runtime.window == SMALL.window
    assert runtime.top_g == SMALL.top_g
    assert runtime.default_threshold == SMALL.default_threshold
    assert runtime.vocab == Vocabulary((1, 2, 3, 4, 5), end_token=True)


def test_the_export_holds_no_local_paths_and_is_reproducible(
    pipeline: dict[str, Path], tmp_path: Path
) -> None:
    again = tmp_path / "again.onnx"
    export.export_deeplog(pipeline["deeplog"], again)

    data = pipeline["deeplog_onnx"].read_bytes()
    assert again.read_bytes() == data
    assert b"stack_trace" not in data
    assert str(Path(export.__file__).parent).encode() not in data  # no source paths


# ---------------------------------------------------------------- parity and the stage


def test_parity_checks_pass_on_faithful_exports(pipeline: dict[str, Path], tmp_path: Path) -> None:
    sessions = _sessions()
    deep = export.deeplog_parity(
        pipeline["deeplog"], pipeline["deeplog_onnx"], sessions["template_ids"].to_list()
    )
    features = pl.read_parquet(pipeline["features"])
    counts, _ = feature_matrix(features)
    names = [c for c in features.columns if c not in ("session_id", "split", "is_anomaly")]
    export.export_pca(pipeline["pca"], names, tmp_path / "pca.onnx")
    pca = export.pca_parity(
        pipeline["pca"], tmp_path / "pca.onnx", counts, sessions["template_ids"].to_list()
    )

    assert deep.passed
    assert deep.scores_differing == 0
    assert deep.windows == sum(len(s) + 1 for s in sessions["template_ids"].to_list())
    assert pca.passed
    assert pca.counts_match
    assert pca.alerts_differing == 0


def test_the_stage_exports_both_models_and_writes_the_report(exported: dict[str, Path]) -> None:
    report = json.loads(exported["report"].read_text(encoding="utf-8"))

    assert report["pca"]["passed"]
    assert report["deeplog"]["passed"]
    assert report["pca"]["sessions"] == 8  # every val and test session
    # Distinct sequences: [1, 2, 3, 4] and [1, 2, 2, 3, 4] are in both splits.
    assert report["deeplog"]["distinct_sessions"] == 6
    assert {p.name for p in exported["onnx"].iterdir()} == {"pca.onnx", "deeplog.onnx"}


def test_a_failed_parity_check_stops_the_stage_after_writing_the_report(
    pipeline: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export, "LOGIT_TOLERANCE", -1.0)  # nothing can pass

    with pytest.raises(export.ParityError, match="deeplog"):
        export.export_hdfs(
            pipeline["pca"],
            pipeline["deeplog"],
            pipeline["features"],
            pipeline["sessions"],
            tmp_path / "onnx",
            tmp_path / "parity.json",
        )

    report = json.loads((tmp_path / "parity.json").read_text(encoding="utf-8"))
    assert report["deeplog"]["passed"] is False
    assert report["pca"]["passed"] is True


# ---------------------------------------------------------------- latency


def test_time_calls_measures_every_call() -> None:
    calls: list[int] = []

    durations = latency.time_calls(lambda: calls.append(1), calls=5, warmup=2)

    assert len(calls) == 7
    assert durations.shape == (5,)
    assert (durations >= 0).all()


def test_the_benchmark_times_both_runtimes_for_every_case(
    pipeline: dict[str, Path],
    exported: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(latency, "_calls_for", lambda items: 3)
    monkeypatch.setattr(latency, "WARMUP_CALLS", 1)

    result = latency.bench_hdfs(
        pipeline["pca"],
        pipeline["deeplog"],
        exported["onnx"],
        pipeline["sessions"],
        tmp_path / "l.json",
    )

    runtimes = {(t["model"], t["runtime"]) for t in result["timings"]}
    assert runtimes == {
        ("deeplog", "PyTorch"),
        ("deeplog", "ONNX Runtime"),
        ("pca", "scikit-learn"),
        ("pca", "ONNX Runtime"),
    }
    assert len(result["timings"]) == 10  # 3 DeepLog cases and 2 PCA cases, 2 runtimes each
    assert all(t["calls"] == 3 and t["p50_ms"] > 0 for t in result["timings"])
    assert result["setup"]["threads"] == 1
    assert set(result["sizes_bytes"]) == {"deeplog.pt", "deeplog.onnx", "pca.joblib", "pca.onnx"}
    assert json.loads((tmp_path / "l.json").read_text(encoding="utf-8")) == result
    assert torch.get_num_threads() > 0  # the thread setting was restored, not left at 1


def test_models_that_are_not_exported_are_timed_with_scikit_learn(
    pipeline: dict[str, Path],
    exported: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(latency, "_calls_for", lambda items: 3)
    monkeypatch.setattr(latency, "WARMUP_CALLS", 1)
    models = tmp_path / "hdfs_v1"
    models.mkdir()
    (models / "pca.joblib").write_bytes(pipeline["pca"].read_bytes())
    features = pl.read_parquet(pipeline["features"])
    x, y = feature_matrix(features.filter(pl.col("split") == "train"))
    joblib.dump(IsolationForestScorer(n_estimators=10).fit(x), models / "iforest.joblib")
    joblib.dump(LogisticRegressionReference().fit(x, y), models / "logreg_reference.joblib")

    result = latency.bench_hdfs(
        models / "pca.joblib",
        pipeline["deeplog"],
        exported["onnx"],
        pipeline["sessions"],
        tmp_path / "l.json",
        logbert_dir=tmp_path / "no_logbert_yet",  # not imported: skipped
    )

    extra = [t for t in result["timings"] if t["model"] in latency.SKLEARN_ONLY]
    assert {(t["model"], t["runtime"], t["case"]) for t in extra} == {
        (m, "scikit-learn", case)
        for m in latency.SKLEARN_ONLY
        for case in ("one session", "batch of 1,024 sessions")
    }
    assert {"iforest.joblib", "logreg_reference.joblib"} <= set(result["sizes_bytes"])
    assert not [t for t in result["timings"] if t["model"] == "logbert"]


def test_windows_of_the_benchmark_session_match_its_length() -> None:
    vocab = Vocabulary((1, 2, 3), end_token=True)
    contexts, _, _ = stack_windows([vocab.encode([1, 2, 3])], 3, vocab.end)

    assert len(contexts) == 3 + 1  # one per template, plus the end token
