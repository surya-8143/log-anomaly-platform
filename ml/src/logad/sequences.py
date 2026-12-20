"""Template sequences for DeepLog and LogBERT-lite: tokens, windows, masks and ranks.

Plain NumPy, no PyTorch, so the same code serves training, the ONNX export check
and a detector that runs ONNX Runtime only.

A session's templates become **tokens**: 0 is padding, 1 is a template the model
never saw in normal training (UNK), and the templates seen there follow in template
ID order. With the end token on, one more token means "the session ends here".

At every position the model reads the ``window`` tokens before it (padded on the
left at the start of a session) and guesses the next one. The **rank** of the token
that really came next is 1 when it was the model's first guess.

A masked model (LogBERT-lite) instead sees the whole session with one position
hidden, and ranks the hidden token the same way (``masked_ranks``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view

Tokens = npt.NDArray[np.int64]
Floats = npt.NDArray[np.float64]
#: A model as the scoring code sees it: (windows, window) tokens -> (windows, vocab size) logits.
LogitsFn = Callable[[Tokens], npt.NDArray[np.floating]]

PAD = 0
UNK = 1
FIRST_TEMPLATE = 2  # the first template's token; PAD and UNK come before it
SCORE_BATCH = 8192  # windows per model call when scoring


@dataclass(frozen=True)
class Vocabulary:
    """Template ID <-> token. Built from normal training sessions only."""

    templates: tuple[int, ...]  # template IDs, sorted; token = FIRST_TEMPLATE + index
    end_token: bool

    @classmethod
    def from_sequences(cls, sequences: Iterable[Sequence[int]], *, end_token: bool) -> Vocabulary:
        return cls(tuple(sorted({t for sequence in sequences for t in sequence})), end_token)

    @property
    def end(self) -> int | None:
        """The "session ends here" token, or None when it is off."""
        return FIRST_TEMPLATE + len(self.templates) if self.end_token else None

    @property
    def size(self) -> int:
        """Number of tokens, PAD and UNK included: the model's input and output size."""
        return FIRST_TEMPLATE + len(self.templates) + int(self.end_token)

    @property
    def candidates(self) -> int:
        """Tokens the model can guess: the templates, and the end token. Ranks run 1 to this."""
        return self.size - FIRST_TEMPLATE

    @cached_property
    def _token(self) -> dict[int, int]:
        return {t: FIRST_TEMPLATE + i for i, t in enumerate(self.templates)}

    def encode(self, template_ids: Sequence[int]) -> Tokens:
        lookup = self._token
        return np.array([lookup.get(t, UNK) for t in template_ids], dtype=np.int64)


def windows(tokens: Tokens, window: int, end: int | None) -> tuple[Tokens, Tokens]:
    """One (previous ``window`` tokens, next token) pair per position of one session.

    ``contexts[i]`` holds the tokens before position ``i``, left-padded with PAD, so
    the first template is predicted from padding alone. With an ``end`` token, the
    last pair asks the model to predict that the session ends.
    """
    targets = tokens if end is None else np.append(tokens, np.int64(end))
    padded = np.concatenate([np.full(window, PAD, dtype=np.int64), tokens])
    contexts = sliding_window_view(padded, window)[: len(targets)]
    return contexts, targets


def stack_windows(
    sequences: Sequence[Tokens], window: int, end: int | None
) -> tuple[Tokens, Tokens, Tokens]:
    """Windows of many sessions in one array, and the index of the session each came from."""
    contexts, targets, owners = [], [], []
    for index, tokens in enumerate(sequences):
        c, t = windows(tokens, window, end)
        contexts.append(c)
        targets.append(t)
        owners.append(np.full(len(t), index, dtype=np.int64))
    return np.concatenate(contexts), np.concatenate(targets), np.concatenate(owners)


@dataclass(frozen=True)
class TrainingPairs:
    """The distinct (window, next token) pairs of the training sessions, with counts.

    Training on each distinct pair weighted by its count gives the same loss as
    training on every window, in a fraction of the time: HDFS sessions repeat a lot.
    """

    contexts: Tokens  # (pairs, window)
    targets: Tokens  # (pairs,)
    counts: Floats  # how often each pair occurs
    windows: int  # all windows, repeats included

    def entropy_floor(self) -> float:
        """The lowest mean loss any model can reach: entropy of the next token given the window.

        Where one window is followed by different tokens, no model can be sure which
        comes next. A model's training loss can only approach this number.
        """
        _, window_of = np.unique(self.contexts, axis=0, return_inverse=True)
        window_of = window_of.ravel()
        per_window = np.bincount(window_of, weights=self.counts)
        share = self.counts / per_window[window_of]
        return float(-(self.counts * np.log(share)).sum() / self.counts.sum())


def training_pairs(
    sequences: Sequence[Tokens], counts: Sequence[int], window: int, end: int | None
) -> TrainingPairs:
    """``sequences``: distinct training sessions; ``counts``: how many sessions had each."""
    contexts, targets, owners = stack_windows(sequences, window, end)
    weights = np.asarray(counts, dtype=np.float64)[owners]
    rows = np.concatenate([contexts, targets[:, None]], axis=1)
    distinct, pair_of = np.unique(rows, axis=0, return_inverse=True)
    pair_counts = np.bincount(pair_of.ravel(), weights=weights)
    return TrainingPairs(
        contexts=np.ascontiguousarray(distinct[:, :window]),
        targets=np.ascontiguousarray(distinct[:, window]),
        counts=pair_counts,
        windows=int(weights.sum()),
    )


def ranks(logits: npt.NDArray[np.floating], targets: Tokens, vocab: Vocabulary) -> Tokens:
    """Where each true next token ranks among the model's guesses: 1 = its first guess.

    ``logits``: (windows, vocab.size) model outputs. PAD and UNK are never guesses.
    A template the vocabulary does not know (UNK) ranks ``vocab.candidates + 1``:
    worse than any guess, because the model has never seen it in a normal session.
    Ties count in the token's favour.
    """
    guesses = logits[:, FIRST_TEMPLATE:]
    true = np.take_along_axis(logits, targets[:, None], axis=1)
    rank = 1 + (guesses > true).sum(axis=1)
    return np.where(targets == UNK, vocab.candidates + 1, rank).astype(np.int64)


def worst_rank(ranks_: Tokens, owners: Tokens, sessions: int) -> Floats:
    """Each session's score: the highest rank at any of its positions."""
    scores = np.zeros(sessions, dtype=np.float64)
    np.maximum.at(scores, owners, ranks_.astype(np.float64))
    return scores


def score_sessions(
    logits: LogitsFn,
    vocab: Vocabulary,
    sequences: Sequence[Sequence[int]],
    window: int,
    batch: int = SCORE_BATCH,
) -> Floats:
    """Each session's score, the worst rank of a token that really came next, from any model.

    ``logits`` is called on at most ``batch`` windows at a time: PyTorch during
    training, ONNX Runtime when serving. Both share this code, so they rank alike.
    """
    if not sequences:
        return np.zeros(0, dtype=np.float64)
    contexts, targets, owners = stack_windows(
        [vocab.encode(s) for s in sequences], window, vocab.end
    )
    contexts = np.ascontiguousarray(contexts)
    outputs = np.concatenate(
        [logits(contexts[start : start + batch]) for start in range(0, len(contexts), batch)]
    )
    return worst_rank(ranks(outputs, targets, vocab), owners, len(sequences))


# ---------------------------------------------------------------- masked-template models (LogBERT)

#: A masked model as the scoring code sees it: (sessions, length) tokens -> (sessions, length,
#: vocab size) logits, one guess for every position.
MaskedLogitsFn = Callable[[Tokens], npt.NDArray[np.floating]]
MASKED_BUDGET = 65_536  # tokens per model call when scoring (rows x length)


def with_end(tokens: Tokens, end: int | None, max_len: int) -> Tokens:
    """A session's tokens with the end token appended, cut to ``max_len`` (end token kept)."""
    if end is None:
        return tokens[:max_len]
    return np.append(tokens[: max_len - 1], np.int64(end))


def masked_ranks(
    logits: MaskedLogitsFn,
    vocab: Vocabulary,
    sequences: Sequence[Sequence[int]],
    mask: int,
    max_len: int,
    budget: int = MASKED_BUDGET,
) -> tuple[Tokens, Tokens]:
    """Hide each position of each session in turn; rank the hidden token among the guesses.

    Every position is hidden once (no randomness), so a session always gets the same
    score. Returns the rank of every position and the index of its session.
    """
    all_ranks: list[Tokens] = []
    all_owners: list[Tokens] = []
    for hidden, targets, owners in _hidden_guesses(logits, vocab, sequences, mask, max_len, budget):
        all_ranks.append(ranks(hidden, targets, vocab))
        all_owners.append(owners)
    if not all_ranks:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
    return np.concatenate(all_ranks), np.concatenate(all_owners)


def masked_surprise(
    logits: MaskedLogitsFn,
    vocab: Vocabulary,
    sequences: Sequence[Sequence[int]],
    mask: int,
    max_len: int,
    budget: int = MASKED_BUDGET,
) -> tuple[Floats, Floats]:
    """Hide each position in turn, as ``masked_ranks``; add up how surprised the model is.

    Returns, per session, its **surprise**: the sum over its known tokens of ``-ln p``,
    where p is the probability the model gives the hidden token among the tokens it
    can guess (a softmax over them). And how many of its tokens are UNK: the model can
    never guess those, so they are counted apart, not given a surprise.
    """
    surprise = np.zeros(len(sequences), dtype=np.float64)
    unseen = np.zeros(len(sequences), dtype=np.float64)
    for hidden, targets, owners in _hidden_guesses(logits, vocab, sequences, mask, max_len, budget):
        guesses = hidden[:, FIRST_TEMPLATE:].astype(np.float64)
        top = guesses.max(axis=1, keepdims=True)
        log_total = top[:, 0] + np.log(np.exp(guesses - top).sum(axis=1))
        known = targets != UNK
        column = np.where(known, targets - FIRST_TEMPLATE, 0)
        nll = log_total - guesses[np.arange(len(targets)), column]
        np.add.at(surprise, owners, np.where(known, nll, 0.0))
        np.add.at(unseen, owners, (~known).astype(np.float64))
    return surprise, unseen


def _hidden_guesses(
    logits: MaskedLogitsFn,
    vocab: Vocabulary,
    sequences: Sequence[Sequence[int]],
    mask: int,
    max_len: int,
    budget: int,
) -> Iterator[tuple[npt.NDArray[np.floating], Tokens, Tokens]]:
    """The model's guesses at each hidden position, with the true token and the session's
    index, in batches. Row k of a session hides its position k. Sessions are grouped by
    length, so little of each call is padding."""
    encoded = [with_end(vocab.encode(s), vocab.end, max_len) for s in sequences]
    order = sorted(range(len(encoded)), key=lambda i: len(encoded[i]))

    def batch_of(group: list[int]) -> tuple[npt.NDArray[np.floating], Tokens, Tokens]:
        length = len(encoded[group[-1]])  # the longest: sorted by length
        rows = sum(len(encoded[i]) for i in group)
        batch = np.full((rows, length), PAD, dtype=np.int64)
        targets = np.empty(rows, dtype=np.int64)
        positions = np.empty(rows, dtype=np.int64)
        owners = np.empty(rows, dtype=np.int64)
        row = 0
        for i in group:
            tokens = encoded[i]
            n = len(tokens)
            batch[row : row + n, :n] = tokens
            batch[np.arange(row, row + n), np.arange(n)] = mask  # row k hides position k
            targets[row : row + n] = tokens
            positions[row : row + n] = np.arange(n)
            owners[row : row + n] = i
            row += n
        out = logits(batch)
        return out[np.arange(rows), positions], targets, owners  # the guess where hidden

    group: list[int] = []
    group_rows = 0
    for i in order:
        length = len(encoded[i])
        if group and (group_rows + length) * length > budget:
            yield batch_of(group)
            group, group_rows = [], 0
        group.append(i)
        group_rows += length
    if group:
        yield batch_of(group)


def count_misses(ranks_: Tokens, owners: Tokens, sessions: int, top_g: int) -> Floats:
    """Each session's score: how many hidden tokens were not among the top ``top_g`` guesses."""
    return np.bincount(owners, weights=(ranks_ > top_g).astype(np.float64), minlength=sessions)
