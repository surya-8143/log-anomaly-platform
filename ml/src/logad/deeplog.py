"""DeepLog (Du, Li, Zheng & Srikumar, CCS 2017): an LSTM that learns which template comes next.

How a session is scored (ADR 0009):

1. Its templates become tokens (``logad.sequences``). The vocabulary comes from
   normal training sessions only.
2. At every position the LSTM reads the previous ``window`` tokens and ranks every
   possible next token. The rank of the token that really came next is 1 when it
   was the model's first guess. With the end token on, the last thing to predict
   is "the session ends here", so a session that stops early is caught as well.
3. The session's score is its worst rank. DeepLog's own rule alerts when the real
   next template is outside the top ``g`` guesses: ``score > g``.

Training uses the normal training sessions only. Each distinct (window, next token)
pair is weighted by how often it occurs, which gives the same loss as training on
every window (``TrainingPairs``). Training is seeded and runs PyTorch's
deterministic algorithms: on one machine, a re-run gives the same model.

PyTorch is in the ``train`` extra (``ml[train]``) only; serving uses the ONNX export.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import torch
from sklearn.metrics import average_precision_score
from torch import Tensor, nn
from torch.nn import functional

from logad.files import write_json
from logad.schemas import SCORES, validated
from logad.sequences import (
    PAD,
    Floats,
    TrainingPairs,
    Vocabulary,
    ranks,
    stack_windows,
    training_pairs,
    worst_rank,
)
from logad.train import SCORED_SPLITS, TrainResult

log = logging.getLogger(__name__)

NAME = "deeplog"
TITLE = "DeepLog (LSTM)"
SCORE_BATCH = 8192  # windows per forward pass when scoring
MODEL_FILE = f"{NAME}.pt"
META_FILE = f"{NAME}.json"


@dataclass(frozen=True)
class DeepLogSettings:
    """Every DeepLog setting: the ``deeplog`` section of params.yaml."""

    window: int = 10  # h: templates the model reads before guessing the next (paper: 10)
    top_g: int = 9  # the paper's rule: alert when the real next template is not in the top g
    end_token: bool = True  # also predict "the session ends here"
    embedding_dim: int = 16
    hidden_size: int = 64  # paper: 64
    num_layers: int = 2  # paper: 2
    epochs: int = 30
    batch_size: int = 2048
    learning_rate: float = 0.003  # Adam, decayed to 0 along a cosine over the epochs
    seed: int = 0

    def __post_init__(self) -> None:
        for name in ("window", "top_g", "embedding_dim", "hidden_size", "num_layers"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.epochs < 1 or self.batch_size < 1 or self.learning_rate <= 0:
            raise ValueError("epochs, batch_size and learning_rate must be positive")

    @classmethod
    def from_mapping(cls, settings: Mapping[str, Any] | None) -> DeepLogSettings:
        """From params.yaml. An unknown key raises, so a typo cannot pass silently."""
        settings = settings or {}
        unknown = sorted(set(settings) - {f.name for f in fields(cls)})
        if unknown:
            raise ValueError(f"unknown deeplog settings: {unknown}")
        return cls(**settings)

    @property
    def default_threshold(self) -> float:
        """``score > top_g`` as a ``score >= threshold`` rule: ranks are whole numbers."""
        return self.top_g + 0.5


class DeepLogNet(nn.Module):
    """Tokens -> embedding -> stacked LSTM -> one logit per possible next token."""

    def __init__(
        self, vocab_size: int, embedding_dim: int, hidden_size: int, num_layers: int
    ) -> None:
        super().__init__()
        self.embedding = nn.Embedding(vocab_size, embedding_dim, padding_idx=PAD)
        self.lstm = nn.LSTM(embedding_dim, hidden_size, num_layers=num_layers, batch_first=True)
        self.head = nn.Linear(hidden_size, vocab_size)

    def forward(self, contexts: Tensor) -> Tensor:
        """(batch, window) tokens -> (batch, vocab size) logits for the next token."""
        hidden, _ = self.lstm(self.embedding(contexts))
        logits: Tensor = self.head(hidden[:, -1])
        return logits


def build_model(vocab: Vocabulary, settings: DeepLogSettings) -> DeepLogNet:
    return DeepLogNet(vocab.size, settings.embedding_dim, settings.hidden_size, settings.num_layers)


@contextmanager
def _deterministic() -> Iterator[None]:
    """PyTorch's deterministic algorithms for the duration, then the previous mode."""
    before = torch.are_deterministic_algorithms_enabled()
    torch.use_deterministic_algorithms(True)
    try:
        yield
    finally:
        torch.use_deterministic_algorithms(before)


def fit(
    pairs: TrainingPairs, vocab: Vocabulary, settings: DeepLogSettings
) -> tuple[DeepLogNet, list[float]]:
    """Train on the weighted pairs; return the model and the mean loss of each epoch.

    Each batch's loss is scaled so that its expected value is the loss over every
    training window; one epoch visits each distinct pair once.
    """
    with _deterministic():
        torch.manual_seed(settings.seed)  # the initial weights
        shuffle = torch.Generator().manual_seed(settings.seed)
        model = build_model(vocab, settings)
        optimizer = torch.optim.Adam(model.parameters(), lr=settings.learning_rate)
        schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=settings.epochs)
        contexts = torch.from_numpy(pairs.contexts)
        targets = torch.from_numpy(pairs.targets)
        weights = torch.from_numpy(pairs.counts / pairs.counts.sum()).float()
        n = len(targets)
        losses: list[float] = []
        model.train()
        for epoch in range(settings.epochs):
            order = torch.randperm(n, generator=shuffle)
            epoch_loss = 0.0
            for start in range(0, n, settings.batch_size):
                batch = order[start : start + settings.batch_size]
                logits: Tensor = model(contexts[batch])
                per_pair = functional.cross_entropy(logits, targets[batch], reduction="none")
                weighted = (per_pair * weights[batch]).sum()
                optimizer.zero_grad()
                (weighted * (n / len(batch))).backward()
                optimizer.step()
                epoch_loss += float(weighted.detach())
            schedule.step()
            losses.append(round(epoch_loss, 6))
            log.info("epoch %d/%d: loss %.4f", epoch + 1, settings.epochs, epoch_loss)
    return model, losses


def logits_of(model: DeepLogNet, contexts: Tensor) -> Tensor:
    """The model's outputs for many windows, in batches, without gradients."""
    model.eval()
    with torch.inference_mode():
        parts: list[Tensor] = [
            model(contexts[start : start + SCORE_BATCH])
            for start in range(0, len(contexts), SCORE_BATCH)
        ]
    return torch.cat(parts) if parts else torch.empty(0, model.head.out_features)


def score_sequences(
    model: DeepLogNet, vocab: Vocabulary, sequences: Sequence[Sequence[int]], window: int
) -> Floats:
    """Each session's score: the worst rank of a token that really came next."""
    if not sequences:
        return np.zeros(0, dtype=np.float64)
    contexts, targets, owners = stack_windows(
        [vocab.encode(s) for s in sequences], window, vocab.end
    )
    logits = logits_of(model, torch.from_numpy(np.ascontiguousarray(contexts))).numpy()
    return worst_rank(ranks(logits, targets, vocab), owners, len(sequences))


def save(
    model_dir: Path,
    model: DeepLogNet,
    vocab: Vocabulary,
    settings: DeepLogSettings,
    training: Mapping[str, Any],
) -> None:
    """``deeplog.pt`` (weights only) and ``deeplog.json`` (what is needed to use them)."""
    model_dir.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), model_dir / MODEL_FILE)
    write_json(
        model_dir / META_FILE,
        {
            "model": NAME,
            "settings": asdict(settings),
            "vocabulary": {"templates": list(vocab.templates), "end_token": vocab.end_token},
            "training": dict(training),
        },
    )


def load(model_dir: Path) -> tuple[DeepLogNet, Vocabulary, DeepLogSettings]:
    """The model ``save`` wrote. ``weights_only`` refuses anything but tensors."""
    meta = json.loads((model_dir / META_FILE).read_text(encoding="utf-8"))
    settings = DeepLogSettings.from_mapping(meta["settings"])
    vocab = Vocabulary(tuple(meta["vocabulary"]["templates"]), meta["vocabulary"]["end_token"])
    model = build_model(vocab, settings)
    model.load_state_dict(torch.load(model_dir / MODEL_FILE, weights_only=True))
    model.eval()
    return model, vocab, settings


def _distinct(frame: pl.DataFrame) -> pl.DataFrame:
    """One row per distinct template sequence, with how many sessions had it."""
    return frame.group_by("template_ids", maintain_order=True).agg(pl.len().alias("sessions"))


def train_deep_hdfs(
    sessions_path: Path,
    model_dir: Path,
    scores_path: Path,
    settings: Mapping[str, Any] | None = None,
) -> TrainResult:
    """sessions.parquet -> deeplog.pt, deeplog.json, train_summary.json and the scores file.

    ``settings``: the ``deeplog`` section of params.yaml. Only validation numbers are
    reported here; the test scores wait for the evaluation, like the baselines'.
    """
    config = DeepLogSettings.from_mapping(settings)
    sessions = pl.read_parquet(sessions_path)
    normal = sessions.filter((pl.col("split") == "train") & ~pl.col("is_anomaly"))
    distinct = _distinct(normal)
    vocab = Vocabulary.from_sequences(
        distinct["template_ids"].to_list(), end_token=config.end_token
    )
    pairs = training_pairs(
        [vocab.encode(s) for s in distinct["template_ids"].to_list()],
        distinct["sessions"].to_list(),
        config.window,
        vocab.end,
    )
    log.info(
        "%s normal training sessions, %s distinct; %s windows, %s distinct pairs; vocabulary %d",
        f"{normal.height:,}",
        f"{distinct.height:,}",
        f"{pairs.windows:,}",
        f"{len(pairs.targets):,}",
        vocab.size,
    )

    started = time.perf_counter()
    model, losses = fit(pairs, vocab, config)
    fit_seconds = time.perf_counter() - started

    scored = sessions.filter(pl.col("split").is_in(SCORED_SPLITS))
    to_score = _distinct(scored)
    by_sequence = to_score.select(
        "template_ids",
        pl.Series(
            f"score_{NAME}",
            score_sequences(model, vocab, to_score["template_ids"].to_list(), config.window),
        ),
    )
    scores = scored.select("session_id", "split", "is_anomaly", "template_ids").join(
        by_sequence, on="template_ids", how="left", maintain_order="left"
    )
    scores = validated(SCORES, scores.drop("template_ids"))

    val = scores.filter(pl.col("split") == "val")
    result = TrainResult(
        model=NAME,
        title=TITLE,
        supervised=False,
        train_sessions=normal.height,
        fit_seconds=round(fit_seconds, 2),
        default_threshold=config.default_threshold,
        default_rule=f"real next template outside the top {config.top_g} guesses",
        val_average_precision=round(
            float(average_precision_score(val["is_anomaly"], val[f"score_{NAME}"])), 4
        ),
        params=asdict(config),
    )
    log.info(
        "%s: fitted in %.1f s, final loss %.4f (floor %.4f), val AP %.4f",
        NAME,
        fit_seconds,
        losses[-1],
        pairs.entropy_floor(),
        result.val_average_precision,
    )

    save(
        model_dir,
        model,
        vocab,
        config,
        {
            "sessions": normal.height,
            "distinct_sequences": distinct.height,
            "windows": pairs.windows,
            "distinct_pairs": len(pairs.targets),
            "entropy_floor": round(pairs.entropy_floor(), 6),
            "loss_by_epoch": losses,
        },
    )
    write_json(model_dir / "train_summary.json", [asdict(result)])
    scores_path.parent.mkdir(parents=True, exist_ok=True)
    scores.write_parquet(scores_path, compression="zstd")
    return result
