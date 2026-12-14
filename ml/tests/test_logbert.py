"""Tests for LogBERT-lite: settings, masking, training, scoring, the stage and the ONNX export.

Needs ml[train] (PyTorch, onnx, onnxscript).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("onnxscript")

from logad import export  # noqa: E402 (after the PyTorch check)
from logad.logbert import (  # noqa: E402
    IGNORE,
    LogBERTNet,
    LogBERTSettings,
    choose_top_g,
    fit,
    length_batches,
    load,
    mask_batch,
    run,
    save,
    score_ranks,
    score_sequences,
    warmup_cosine,
)
from logad.runtime import DeepLogRuntime, LogBERTRuntime, load_detector  # noqa: E402
from logad.schemas import SPLITS  # noqa: E402
from logad.sequences import PAD, Vocabulary, with_end  # noqa: E402

# Small enough to train in a few seconds on a laptop CPU.
TINY = LogBERTSettings(
    d_model=32, heads=2, layers=2, ff_dim=64, dropout=0.0, max_len=16, epochs=12,
    samples_per_epoch=512, batch_size=64, learning_rate=0.005, top_g_grid=(1, 2),
)  # fmt: skip

# A tiny "grammar": normal sessions are 1 2 3 4, or 1 2 2 3 4 (rarer).
NORMAL = [[1, 2, 3, 4], [1, 2, 2, 3, 4]]
NORMAL_COUNTS = [80, 20]


def _tokens(vocab: Vocabulary, sequences: list[list[int]]) -> list[np.ndarray]:
    return [with_end(vocab.encode(s), vocab.end, TINY.max_len) for s in sequences]


@pytest.fixture(scope="module")
def trained() -> tuple[LogBERTNet, Vocabulary]:
    vocab = Vocabulary.from_sequences(NORMAL, end_token=True)
    model, _ = fit(_tokens(vocab, NORMAL), NORMAL_COUNTS, vocab, TINY)
    return model, vocab


# ---------------------------------------------------------------- settings


def test_an_unknown_setting_is_an_error() -> None:
    with pytest.raises(ValueError, match="unknown logbert settings"):
        LogBERTSettings.from_mapping({"d_modle": 64})


def test_settings_from_json_turn_the_grid_into_a_tuple() -> None:
    settings = LogBERTSettings.from_mapping({"top_g_grid": [1, 4], "epochs": 3})

    assert (settings.top_g_grid, settings.epochs) == ((1, 4), 3)
    assert settings.as_dict()["top_g_grid"] == [1, 4]  # back to JSON


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ({"d_model": 30, "heads": 4}, "divisible"),
        ({"mask_ratio": 0.0}, "mask_ratio"),
        ({"mask_ratio": 1.0}, "mask_ratio"),
        ({"layers": 0}, "layers"),
        ({"max_len": 1}, "max_len"),
        ({"top_g_grid": []}, "top_g_grid"),
        ({"top_g_grid": [0, 1]}, "top_g_grid"),
    ],
)
def test_impossible_settings_are_rejected(bad: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        LogBERTSettings.from_mapping(bad)


# ---------------------------------------------------------------- the network and training


def test_the_model_guesses_every_position_but_never_the_mask() -> None:
    vocab = Vocabulary((1, 2, 3), end_token=True)  # size 6; MASK = 6
    model = LogBERTNet(vocab, TINY)

    out = model(torch.tensor([[2, 6, 3, 0], [2, 3, 4, 5]]))

    assert tuple(out.shape) == (2, 4, vocab.size)
    assert model.mask_token == vocab.size


def test_padding_does_not_change_the_other_positions() -> None:
    vocab = Vocabulary((1, 2, 3), end_token=True)
    model = LogBERTNet(vocab, TINY).eval()

    short = model(torch.tensor([[2, 6, 3]]))
    padded = model(torch.tensor([[2, 6, 3, PAD, PAD]]))

    torch.testing.assert_close(padded[:, :3], short, atol=1e-5, rtol=1e-5)


def test_masking_hides_at_least_one_token_and_only_hidden_ones_are_targets() -> None:
    rng = np.random.default_rng(0)
    sessions = [np.array([2, 3, 4]), np.array([2, 3, 3, 3, 3, 3, 4])]

    inputs, targets = mask_batch(sessions, rng, ratio=0.01, mask=9)

    assert inputs.shape == targets.shape == (2, 7)
    assert inputs[0, 3:].tolist() == [PAD] * 4  # after the end: padding, no target
    assert targets[0, 3:].tolist() == [IGNORE] * 4
    for row, tokens in enumerate(sessions):
        hidden = inputs[row, : len(tokens)] == 9
        assert hidden.sum() >= 1
        assert targets[row, : len(tokens)][hidden].tolist() == tokens[hidden].tolist()
        assert (targets[row, : len(tokens)][~hidden] == IGNORE).all()
        assert inputs[row, : len(tokens)][~hidden].tolist() == tokens[~hidden].tolist()


def test_length_batches_use_every_pick_once_with_similar_lengths() -> None:
    rng = np.random.default_rng(0)
    lengths = np.array([3, 30, 5, 300, 4])
    picks = rng.choice(5, size=200)

    batches = length_batches(picks, lengths, batch_size=16, rng=rng)

    assert sorted(np.concatenate(batches).tolist()) == sorted(picks.tolist())
    assert max(len(b) for b in batches) == 16
    long_ones = int((lengths[picks] == 300).sum())
    with_long = sum(int(lengths[b].max()) == 300 for b in batches)
    assert with_long <= long_ones // 16 + 2  # together in a few batches, not spread over all


def test_the_learning_rate_warms_up_then_decays_to_zero() -> None:
    factor = warmup_cosine(100)

    assert factor(0) == pytest.approx(0.2)  # warm-up: 5 steps
    assert factor(4) == pytest.approx(1.0)
    assert factor(5) == pytest.approx(1.0)
    assert factor(99) == pytest.approx(0.0, abs=1e-3)


def test_normal_sessions_miss_nothing(trained: tuple[LogBERTNet, Vocabulary]) -> None:
    model, vocab = trained

    assert score_sequences(model, vocab, NORMAL, TINY.max_len, top_g=1).tolist() == [0.0, 0.0]


def test_wrong_order_a_cut_off_session_and_a_new_template_miss_more(
    trained: tuple[LogBERTNet, Vocabulary],
) -> None:
    model, vocab = trained

    scores = score_sequences(model, vocab, [[1, 3, 2, 4], [1, 2], [1, 7, 3, 4]], TINY.max_len, 1)

    assert (scores >= 1).all()


def test_training_on_the_cpu_is_reproducible() -> None:
    vocab = Vocabulary.from_sequences(NORMAL, end_token=True)
    short = LogBERTSettings.from_mapping({**TINY.as_dict(), "epochs": 2})

    first, losses = fit(_tokens(vocab, NORMAL), NORMAL_COUNTS, vocab, short)
    second, again = fit(_tokens(vocab, NORMAL), NORMAL_COUNTS, vocab, short)

    assert losses == again
    for (name, a), (_, b) in zip(
        first.state_dict().items(), second.state_dict().items(), strict=True
    ):
        assert torch.equal(a, b), name


def test_the_best_g_on_validation_wins_and_ties_go_to_the_smaller_g() -> None:
    ranks_ = np.array([1, 2, 1, 3, 1, 1])
    owners = np.array([0, 0, 1, 1, 2, 2])  # misses at g=1: 1, 1, 0; at g=2: 0, 1, 0
    rows = np.array([0, 1, 2])

    best, by_g = choose_top_g(ranks_, owners, 3, rows, np.array([False, True, False]), [1, 2, 3])

    assert by_g == {1: 0.5, 2: 1.0, 3: 0.3333}
    assert best == 2
    tie, by_g = choose_top_g(ranks_, owners, 3, rows, np.array([True, True, False]), [4, 3])
    assert by_g[3] == by_g[4]  # no misses at all: the same AP
    assert tie == 3


def test_a_saved_model_scores_the_same_after_loading(
    trained: tuple[LogBERTNet, Vocabulary], tmp_path: Path
) -> None:
    model, vocab = trained
    save(tmp_path, model, vocab, TINY, 2, {"sessions": 100})

    loaded, loaded_vocab, settings, top_g = load(tmp_path)

    assert (loaded_vocab, settings, top_g) == (vocab, TINY, 2)
    sequences = [*NORMAL, [1, 3, 2, 4]]
    assert np.array_equal(
        score_ranks(loaded, vocab, sequences, TINY.max_len)[0],
        score_ranks(model, vocab, sequences, TINY.max_len)[0],
    )


# ---------------------------------------------------------------- the stage, as Kaggle runs it


def _sessions() -> pl.DataFrame:
    """Like the Kaggle bundle: no labels for the test split."""
    rows: list[tuple[str, list[int], bool | None, str]] = []
    for i in range(60):
        rows.append((f"blk_{i}", NORMAL[i % 5 == 0], False, "train"))
    rows.append(("blk_100", [1, 7, 7], True, "train"))  # 7 only in an anomalous training session
    rows += [
        ("blk_200", [1, 2, 3, 4], False, "val"),
        ("blk_201", [1, 7, 7], True, "val"),
        ("blk_202", [1, 2], True, "val"),
        ("blk_203", [1, 2, 2, 3, 4], False, "val"),
        ("blk_300", [1, 2, 2, 3, 4], None, "test"),
        ("blk_301", [1, 3, 2, 4], None, "test"),
    ]
    return pl.DataFrame(
        rows,
        schema={
            "session_id": pl.String,
            "template_ids": pl.List(pl.UInt32),
            "is_anomaly": pl.Boolean,
            "split": SPLITS,
        },
        orient="row",
    )


@pytest.fixture(scope="module")
def stage(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """``run`` once on the tiny sessions: train, score, export, check, metrics."""
    root = tmp_path_factory.mktemp("logbert")
    sessions = root / "sessions.parquet"
    _sessions().write_parquet(sessions)
    run(sessions, root / "out", TINY.as_dict())
    return {"sessions": sessions, "out": root / "out"}


def test_the_stage_needs_no_test_labels_and_scores_val_and_test(stage: dict[str, Path]) -> None:
    scores = pl.read_parquet(stage["out"] / "scores_logbert.parquet")

    assert scores.columns == ["session_id", "split", "score_logbert"]
    assert scores["session_id"].to_list() == [
        "blk_200", "blk_201", "blk_202", "blk_203", "blk_300", "blk_301",
    ]  # fmt: skip
    by_id = dict(zip(scores["session_id"], scores["score_logbert"], strict=True))
    assert by_id["blk_200"] == by_id["blk_203"] == by_id["blk_300"] == 0.0
    assert min(by_id["blk_201"], by_id["blk_202"], by_id["blk_301"]) >= 1.0


def test_the_stage_writes_model_summary_and_metrics(stage: dict[str, Path]) -> None:
    out = stage["out"]
    summary = json.loads((out / "train_summary.json").read_text(encoding="utf-8"))[0]
    meta = json.loads((out / "logbert.json").read_text(encoding="utf-8"))
    metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))

    assert (summary["model"], summary["train_sessions"], summary["supervised"]) == (
        "logbert",
        60,
        False,
    )
    assert summary["val_average_precision"] == 1.0
    assert summary["params"]["top_g"] == meta["top_g"] == metrics["top_g"] == 1
    assert meta["vocabulary"]["templates"] == [1, 2, 3, 4]  # 7 was only in an anomaly
    assert meta["training"]["distinct_sequences"] == 2
    assert len(meta["training"]["loss_by_epoch"]) == TINY.epochs
    assert metrics["parity"]["passed"] is True
    assert metrics["parity"]["scores_differing"] == 0
    assert metrics["environment"]["device"] == "cpu"
    assert metrics["environment"]["logad"] == "local checkout"  # no local paths
    assert metrics["bytes"]["onnx"] == (out / "logbert.onnx").stat().st_size


def test_onnx_logbert_scores_like_pytorch(stage: dict[str, Path]) -> None:
    model, vocab, settings, top_g = load(stage["out"])
    runtime = LogBERTRuntime(stage["out"] / "logbert.onnx")
    sequences = [*NORMAL, [1, 3, 2, 4], [1, 2], [1, 7], [2] * 40]  # the last is cut to max_len

    assert (runtime.top_g, runtime.max_len, runtime.vocab) == (top_g, settings.max_len, vocab)
    assert runtime.default_threshold == 0.5
    assert np.array_equal(
        runtime.score(sequences), score_sequences(model, vocab, sequences, settings.max_len, top_g)
    )


def test_the_export_holds_no_local_paths_and_is_reproducible(
    stage: dict[str, Path], tmp_path: Path
) -> None:
    again = tmp_path / "again.onnx"
    export.export_logbert(stage["out"], again)

    data = (stage["out"] / "logbert.onnx").read_bytes()
    assert again.read_bytes() == data
    assert b"stack_trace" not in data
    assert str(Path(export.__file__).parent).encode() not in data


def test_load_detector_knows_logbert_and_other_runtimes_refuse_it(stage: dict[str, Path]) -> None:
    path = stage["out"] / "logbert.onnx"

    assert isinstance(load_detector(path), LogBERTRuntime)
    with pytest.raises(ValueError, match="not deeplog"):
        DeepLogRuntime(path)


def test_parity_notices_a_different_model(stage: dict[str, Path], tmp_path: Path) -> None:
    model, vocab, settings, top_g = load(stage["out"])
    with torch.no_grad():
        model.head.bias.add_(0.5)  # a changed model, checked against the old export
    save(tmp_path, model, vocab, settings, top_g, {})

    parity = export.logbert_parity(tmp_path, stage["out"] / "logbert.onnx", NORMAL)

    assert not parity.passed
    assert parity.max_abs_logit_diff > export.LOGIT_TOLERANCE
    assert parity.hidden_positions == 11  # 5 + 6: every position, end token included


def test_the_benchmark_times_one_session_of_masked_inputs(
    stage: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from logad import latency

    monkeypatch.setattr(latency, "_calls_for", lambda items: 3)
    monkeypatch.setattr(latency, "WARMUP_CALLS", 1)

    timings = latency.bench_logbert(stage["out"], stage["out"] / "logbert.onnx", [1, 2, 3, 4])

    assert [(t.runtime, t.case, t.items) for t in timings] == [
        ("PyTorch", "one session (5 masked inputs)", 5),
        ("ONNX Runtime", "one session (5 masked inputs)", 5),
    ]
    assert latency.masked_inputs(np.array([2, 3, 4]), 9).tolist() == [
        [9, 3, 4],
        [2, 9, 4],
        [2, 3, 9],
    ]
