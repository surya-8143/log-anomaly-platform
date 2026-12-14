"""Tests for DeepLog: settings, training, scoring and the pipeline stage. Needs ml[train]."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import polars as pl
import pytest

torch = pytest.importorskip("torch")

from logad.deeplog import (  # noqa: E402 (after the PyTorch check)
    DeepLogNet,
    DeepLogSettings,
    fit,
    load,
    save,
    score_sequences,
    train_deep_hdfs,
)
from logad.schemas import SCORES, SPLITS, validated  # noqa: E402
from logad.sequences import Vocabulary, training_pairs  # noqa: E402

# Small enough to train in about a second on a laptop CPU.
TINY = DeepLogSettings(
    window=3, embedding_dim=8, hidden_size=16, num_layers=1, epochs=60, batch_size=64,
    learning_rate=0.02,
)  # fmt: skip

# A tiny "grammar": normal sessions are 1 2 3 4, or 1 2 2 3 4 (rarer).
NORMAL = [[1, 2, 3, 4], [1, 2, 2, 3, 4]]
NORMAL_COUNTS = [80, 20]


@pytest.fixture(scope="module")
def trained() -> tuple[DeepLogNet, Vocabulary]:
    vocab = Vocabulary.from_sequences(NORMAL, end_token=True)
    pairs = training_pairs([vocab.encode(s) for s in NORMAL], NORMAL_COUNTS, TINY.window, vocab.end)
    model, _ = fit(pairs, vocab, TINY)
    return model, vocab


# ---------------------------------------------------------------- settings


def test_defaults_are_the_papers_hdfs_settings() -> None:
    settings = DeepLogSettings()

    assert (settings.window, settings.top_g, settings.hidden_size, settings.num_layers) == (
        10,
        9,
        64,
        2,
    )
    assert settings.default_threshold == 9.5  # ranks are whole numbers: rank > 9


def test_an_unknown_setting_is_an_error() -> None:
    with pytest.raises(ValueError, match="windw"):
        DeepLogSettings.from_mapping({"windw": 5})


def test_settings_from_params_override_the_defaults() -> None:
    assert DeepLogSettings.from_mapping({"top_g": 5}).top_g == 5
    assert DeepLogSettings.from_mapping(None) == DeepLogSettings()


@pytest.mark.parametrize("field", ["window", "top_g", "hidden_size", "epochs"])
def test_sizes_below_one_are_rejected(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        DeepLogSettings.from_mapping({field: 0})


# ---------------------------------------------------------------- model and training


def test_the_model_gives_one_logit_per_token() -> None:
    model = DeepLogNet(vocab_size=7, embedding_dim=4, hidden_size=8, num_layers=2)

    logits = model(torch.zeros((5, 10), dtype=torch.int64))

    assert tuple(logits.shape) == (5, 7)


def test_normal_sessions_score_rank_one(trained: tuple[DeepLogNet, Vocabulary]) -> None:
    model, vocab = trained

    scores = score_sequences(model, vocab, NORMAL, TINY.window)

    # The rare branch (2 after 2) is the model's second guess at most.
    assert scores[0] == 1.0
    assert scores[1] <= 2.0


def test_wrong_order_a_cut_off_session_and_a_new_template_score_higher(
    trained: tuple[DeepLogNet, Vocabulary],
) -> None:
    model, vocab = trained

    swapped, cut_off, unseen = score_sequences(
        model, vocab, [[1, 3, 2, 4], [1, 2], [1, 2, 9, 3, 4]], TINY.window
    )

    assert swapped > 2.0
    assert cut_off > 2.0  # caught only because the end token must be predicted
    assert unseen == vocab.candidates + 1  # 9 never occurred in a normal session


def test_training_is_reproducible_and_leaves_the_global_mode_alone() -> None:
    vocab = Vocabulary.from_sequences(NORMAL, end_token=True)
    pairs = training_pairs([vocab.encode(s) for s in NORMAL], NORMAL_COUNTS, 3, vocab.end)
    short = replace(TINY, epochs=3)
    before = torch.are_deterministic_algorithms_enabled()

    first, first_losses = fit(pairs, vocab, short)
    second, second_losses = fit(pairs, vocab, short)

    assert first_losses == second_losses
    assert len(first_losses) == 3
    for name, tensor in first.state_dict().items():
        assert torch.equal(tensor, second.state_dict()[name]), name
    assert torch.are_deterministic_algorithms_enabled() == before


def test_a_saved_model_scores_the_same_after_loading(
    trained: tuple[DeepLogNet, Vocabulary], tmp_path: Path
) -> None:
    model, vocab = trained
    save(tmp_path, model, vocab, TINY, {"sessions": 100})

    loaded, loaded_vocab, loaded_settings = load(tmp_path)

    assert loaded_vocab == vocab
    assert loaded_settings == TINY
    sessions = [[1, 2, 3, 4], [1, 3, 2, 4], [1, 2]]
    assert np.array_equal(
        score_sequences(model, vocab, sessions, TINY.window),
        score_sequences(loaded, loaded_vocab, sessions, TINY.window),
    )


def test_no_sessions_no_scores(trained: tuple[DeepLogNet, Vocabulary]) -> None:
    model, vocab = trained

    assert score_sequences(model, vocab, [], TINY.window).shape == (0,)


# ---------------------------------------------------------------- the pipeline stage


def _sessions() -> pl.DataFrame:
    rows: list[tuple[str, list[int], bool, str]] = []
    for i in range(60):
        rows.append((f"blk_{i}", NORMAL[i % 5 == 0], False, "train"))
    rows.append(("blk_100", [1, 7, 7], True, "train"))  # 7 only in an anomalous training session
    rows += [
        ("blk_200", [1, 2, 3, 4], False, "val"),
        ("blk_201", [1, 7, 7], True, "val"),
        ("blk_202", [1, 2], True, "val"),
        ("blk_300", [1, 2, 2, 3, 4], False, "test"),
        ("blk_301", [1, 3, 2, 4], True, "test"),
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


def test_the_stage_writes_model_summary_and_validated_scores(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions.parquet"
    _sessions().write_parquet(sessions)
    model_dir = tmp_path / "models"
    scores_path = tmp_path / "scores_deeplog.parquet"

    result = train_deep_hdfs(sessions, model_dir, scores_path, {**asdict(TINY), "epochs": 40})

    assert result.model == "deeplog"
    assert result.train_sessions == 60  # normal training sessions only
    assert result.default_threshold == 9.5
    assert result.val_average_precision == 1.0
    summary = json.loads((model_dir / "train_summary.json").read_text(encoding="utf-8"))
    assert summary[0]["params"]["epochs"] == 40
    meta = json.loads((model_dir / "deeplog.json").read_text(encoding="utf-8"))
    assert meta["vocabulary"]["templates"] == [1, 2, 3, 4]  # 7 was only in an anomaly
    assert meta["training"]["distinct_sequences"] == 2
    assert len(meta["training"]["loss_by_epoch"]) == 40
    assert (model_dir / "deeplog.pt").is_file()

    scores = validated(SCORES, pl.read_parquet(scores_path))
    assert scores["session_id"].to_list() == ["blk_200", "blk_201", "blk_202", "blk_300", "blk_301"]
    by_id = dict(zip(scores["session_id"], scores["score_deeplog"], strict=True))
    assert by_id["blk_201"] == 6.0  # unseen template: 5 candidates (4 templates + end) + 1
    assert by_id["blk_202"] > by_id["blk_200"]  # cut off
    assert by_id["blk_301"] > by_id["blk_300"]  # wrong order
