"""Tests for the template-sequence helpers behind DeepLog (no PyTorch needed)."""

from __future__ import annotations

import math

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from logad.sequences import (
    FIRST_TEMPLATE,
    PAD,
    UNK,
    Vocabulary,
    ranks,
    stack_windows,
    training_pairs,
    windows,
    worst_rank,
)

# ---------------------------------------------------------------- vocabulary


def test_vocabulary_is_sorted_template_ids_after_pad_and_unk() -> None:
    vocab = Vocabulary.from_sequences([[7, 3], [3, 5]], end_token=False)

    assert vocab.templates == (3, 5, 7)
    assert vocab.encode([3, 5, 7]).tolist() == [FIRST_TEMPLATE, FIRST_TEMPLATE + 1, 4]
    assert (vocab.size, vocab.candidates, vocab.end) == (5, 3, None)


def test_the_end_token_comes_after_the_templates() -> None:
    vocab = Vocabulary.from_sequences([[3, 5]], end_token=True)

    assert vocab.end == 4
    assert (vocab.size, vocab.candidates) == (5, 3)  # PAD, UNK, 3, 5, END


def test_a_template_unseen_in_training_becomes_unk() -> None:
    vocab = Vocabulary.from_sequences([[3]], end_token=True)

    assert vocab.encode([3, 99]).tolist() == [FIRST_TEMPLATE, UNK]


# ---------------------------------------------------------------- windows


def test_windows_are_left_padded_and_end_with_the_end_token() -> None:
    contexts, targets = windows(np.array([2, 3, 4]), window=2, end=9)

    assert contexts.tolist() == [[PAD, PAD], [PAD, 2], [2, 3], [3, 4]]
    assert targets.tolist() == [2, 3, 4, 9]


def test_without_an_end_token_every_target_is_a_template() -> None:
    contexts, targets = windows(np.array([2, 3, 4]), window=2, end=None)

    assert contexts.tolist() == [[PAD, PAD], [PAD, 2], [2, 3]]
    assert targets.tolist() == [2, 3, 4]


def test_a_window_longer_than_the_session_is_mostly_padding() -> None:
    contexts, targets = windows(np.array([5]), window=4, end=6)

    assert contexts.tolist() == [[PAD] * 4, [PAD, PAD, PAD, 5]]
    assert targets.tolist() == [5, 6]


def test_stacked_windows_remember_their_session() -> None:
    contexts, targets, owners = stack_windows([np.array([2]), np.array([3, 4])], 1, end=None)

    assert contexts.tolist() == [[PAD], [PAD], [3]]
    assert targets.tolist() == [2, 3, 4]
    assert owners.tolist() == [0, 1, 1]


# ---------------------------------------------------------------- training pairs


def test_repeated_windows_collapse_into_counted_pairs() -> None:
    # Session [2, 2] seen 10 times: windows (PAD->2), (2->2), (2->END) ten times each.
    # Session [2] seen 5 times: (PAD->2), (2->END).
    pairs = training_pairs([np.array([2, 2]), np.array([2])], [10, 5], window=1, end=3)

    found = {
        (tuple(c), int(t)): float(n)
        for c, t, n in zip(pairs.contexts.tolist(), pairs.targets, pairs.counts, strict=True)
    }
    assert found == {((PAD,), 2): 15.0, ((2,), 2): 10.0, ((2,), 3): 15.0}
    assert pairs.windows == 10 * 3 + 5 * 2


@given(
    st.lists(
        st.tuples(
            st.lists(st.integers(FIRST_TEMPLATE, 6), min_size=1, max_size=12),
            st.integers(1, 50),
        ),
        min_size=1,
        max_size=8,
    ),
    st.integers(1, 5),
)
def test_the_counts_add_up_to_every_window(
    sessions: list[tuple[list[int], int]], window: int
) -> None:
    sequences = [np.array(s, dtype=np.int64) for s, _ in sessions]
    counts = [n for _, n in sessions]

    pairs = training_pairs(sequences, counts, window, end=7)

    assert pairs.counts.sum() == pairs.windows == sum(n * (len(s) + 1) for s, n in sessions)
    rows = np.concatenate([pairs.contexts, pairs.targets[:, None]], axis=1)
    assert len(np.unique(rows, axis=0)) == len(rows)  # every pair once


def test_a_predictable_next_token_has_zero_entropy_floor() -> None:
    pairs = training_pairs([np.array([2, 3])], [100], window=1, end=4)

    assert pairs.entropy_floor() == pytest.approx(0.0)


def test_a_coin_flip_next_token_has_a_floor_of_log_2_per_window() -> None:
    # After PAD comes 2 or 3, half the time each; everything after that is certain.
    pairs = training_pairs([np.array([2]), np.array([3])], [50, 50], window=1, end=4)

    assert pairs.entropy_floor() == pytest.approx(math.log(2) / 2)  # 1 uncertain window of 2


# ---------------------------------------------------------------- ranks


def test_rank_one_is_the_first_guess_and_pad_unk_never_count() -> None:
    vocab = Vocabulary((3, 5), end_token=True)  # tokens: PAD, UNK, 3->2, 5->3, END=4
    logits = np.array(
        [
            [9.0, 9.0, 0.3, 0.2, 0.1],  # huge PAD and UNK logits do not push anything down
            [0.0, 0.0, 0.3, 0.2, 0.1],
            [0.0, 0.0, 0.3, 0.3, 0.1],  # a tie counts in the token's favour
            [0.0, 0.0, 0.3, 0.2, 0.1],
        ],
        dtype=np.float32,
    )
    targets = np.array([2, 4, 3, UNK])

    assert ranks(logits, targets, vocab).tolist() == [1, 3, 1, vocab.candidates + 1]


def test_a_session_scores_its_worst_rank() -> None:
    scores = worst_rank(np.array([1, 4, 2, 1, 1]), np.array([0, 0, 0, 2, 2]), sessions=3)

    assert scores.tolist() == [4.0, 0.0, 1.0]  # session 1 had no windows
