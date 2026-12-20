"""Tests for the template-sequence helpers behind DeepLog (no PyTorch needed)."""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from logad.sequences import (
    FIRST_TEMPLATE,
    PAD,
    UNK,
    Tokens,
    Vocabulary,
    count_misses,
    masked_ranks,
    masked_surprise,
    ranks,
    stack_windows,
    training_pairs,
    windows,
    with_end,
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


# ---------------------------------------------------------------- masked models (LogBERT)

VOCAB = Vocabulary((3, 5), end_token=True)  # tokens: PAD, UNK, 3->2, 5->3, END=4
MASK = VOCAB.size  # 5


def _always_guesses(token: int) -> Callable[[Tokens], np.ndarray]:
    """A fake masked model whose first guess, everywhere, is ``token``."""

    def logits(batch: Tokens) -> np.ndarray:
        out = np.zeros((*batch.shape, VOCAB.size), dtype=np.float32)
        out[..., token] = 1.0
        return out

    return logits


def test_with_end_appends_the_end_token_and_keeps_it_when_cutting() -> None:
    tokens = np.array([2, 3, 2, 3])

    assert with_end(tokens, 4, max_len=10).tolist() == [2, 3, 2, 3, 4]
    assert with_end(tokens, 4, max_len=3).tolist() == [2, 3, 4]
    assert with_end(tokens, None, max_len=3).tolist() == [2, 3, 2]


def test_each_position_is_hidden_once_and_ranked() -> None:
    ranks_, owners = masked_ranks(_always_guesses(2), VOCAB, [[3, 5, 3]], MASK, max_len=10)

    # tokens 2 3 2 END: the model always guesses 2 first, so 3 and END rank second
    assert ranks_.tolist() == [1, 2, 1, 2]
    assert owners.tolist() == [0, 0, 0, 0]


def test_row_k_of_a_session_hides_position_k_and_nothing_else() -> None:
    seen: list[Tokens] = []

    def recording(batch: Tokens) -> np.ndarray:
        seen.append(batch.copy())
        return _always_guesses(2)(batch)

    masked_ranks(recording, VOCAB, [[3, 5]], MASK, max_len=10)

    assert [b.tolist() for b in seen] == [[[MASK, 3, 4], [2, MASK, 4], [2, 3, MASK]]]


def test_an_unknown_template_ranks_last_even_when_hidden() -> None:
    ranks_, _ = masked_ranks(_always_guesses(2), VOCAB, [[9]], MASK, max_len=10)

    assert ranks_.tolist() == [VOCAB.candidates + 1, 2]  # UNK, then END


def test_shorter_sessions_are_padded_in_a_shared_call() -> None:
    seen: list[Tokens] = []

    def recording(batch: Tokens) -> np.ndarray:
        seen.append(batch.copy())
        return _always_guesses(2)(batch)

    masked_ranks(recording, VOCAB, [[3, 5, 3], [3]], MASK, max_len=10)

    assert len(seen) == 1
    assert seen[0][:2].tolist() == [[MASK, 4, PAD, PAD], [2, MASK, PAD, PAD]]  # [3]: sorted first


@given(
    sequences=st.lists(st.lists(st.sampled_from([3, 5, 9]), min_size=1, max_size=12), max_size=8),
    budget=st.integers(1, 200),
    max_len=st.integers(2, 15),
)
def test_scores_do_not_depend_on_how_sessions_are_batched(
    sequences: list[list[int]], budget: int, max_len: int
) -> None:
    model = _always_guesses(3)
    ranks_, owners = masked_ranks(model, VOCAB, sequences, MASK, max_len, budget=budget)
    one_call, one_owners = masked_ranks(model, VOCAB, sequences, MASK, max_len, budget=10**9)

    lengths = [min(len(s) + 1, max_len) for s in sequences]
    assert np.bincount(owners, minlength=len(sequences)).tolist() == lengths
    for g in (1, 2):
        assert np.array_equal(
            count_misses(ranks_, owners, len(sequences), g),
            count_misses(one_call, one_owners, len(sequences), g),
        )


def test_a_session_scores_how_many_hidden_tokens_were_missed() -> None:
    ranks_ = np.array([1, 3, 2, 1, 5, 1])
    owners = np.array([0, 0, 0, 2, 2, 2])

    assert count_misses(ranks_, owners, sessions=3, top_g=1).tolist() == [2.0, 0.0, 1.0]
    assert count_misses(ranks_, owners, sessions=3, top_g=2).tolist() == [1.0, 0.0, 1.0]


def test_surprise_adds_minus_log_p_of_each_hidden_token_and_counts_unknown_apart() -> None:
    # The fake model's logits: 1 for token 2, 0 for the other candidates (3 and END)
    p_first, p_other = math.e / (math.e + 2), 1 / (math.e + 2)

    surprise, unseen = masked_surprise(
        _always_guesses(2), VOCAB, [[3, 5, 3], [9], []], MASK, max_len=10
    )

    expected = [
        -2 * math.log(p_first) - 2 * math.log(p_other),  # 2 3 2 END
        -math.log(p_other),  # UNK END: only END has a surprise
        -math.log(p_other),  # END alone
    ]
    np.testing.assert_allclose(surprise, expected)
    assert unseen.tolist() == [0.0, 1.0, 0.0]


def test_surprise_does_not_depend_on_how_sessions_are_batched() -> None:
    sequences = [[3, 5, 3, 3], [5], [3, 9, 5], [5, 5, 5, 5, 5, 5]]

    small = masked_surprise(_always_guesses(3), VOCAB, sequences, MASK, 10, budget=4)
    one_call = masked_surprise(_always_guesses(3), VOCAB, sequences, MASK, 10, budget=10**9)

    np.testing.assert_allclose(small[0], one_call[0])
    np.testing.assert_array_equal(small[1], one_call[1])


def test_no_sessions_no_ranks() -> None:
    ranks_, owners = masked_ranks(_always_guesses(2), VOCAB, [], MASK, max_len=10)

    assert (len(ranks_), len(owners)) == (0, 0)
    assert count_misses(ranks_, owners, sessions=0, top_g=1).tolist() == []
