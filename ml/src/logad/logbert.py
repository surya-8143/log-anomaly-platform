"""LogBERT-lite: a small transformer that fills in hidden templates.

After LogBERT (Guo, Yuan & Wu, IJCNN 2021).

How it works (ADR 0012):

1. **Training** (normal training sessions only): in each session about 30 % of the
   templates are replaced by a MASK token. The transformer reads the whole session,
   in both directions, and learns to guess what was hidden (masked template
   prediction, as in BERT). The paper's second objective (a hypersphere around
   normal sessions) is left out: that is the "lite".
2. **Scoring:** each position of a session is hidden once in turn, so a session
   always gets the same score. The score is **how many hidden templates were not
   among the model's top g guesses**. g is chosen on the validation split (best AP).

A session ends with an end token, like DeepLog's, so a session that stops early
leaves a guess unexplained too.

Training needs PyTorch and runs on Kaggle's GPU (``ml/notebooks/kaggle_logbert.ipynb``)
or, slowly, on a CPU. Scoring always runs on the CPU, where PyTorch and the ONNX
export give the same answers (``run`` checks that). Serving uses the ONNX file only
(``logad.runtime.LogBERTRuntime``).
"""

from __future__ import annotations

import importlib.metadata
import json
import logging
import math
import platform
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import polars as pl
import torch
from sklearn.metrics import average_precision_score
from torch import Tensor, nn
from torch.nn import functional

from logad.files import write_json
from logad.sequences import (
    PAD,
    Floats,
    Tokens,
    Vocabulary,
    count_misses,
    masked_ranks,
    with_end,
)
from logad.train import SCORED_SPLITS, TrainResult

log = logging.getLogger(__name__)

NAME = "logbert"
TITLE = "LogBERT-lite (transformer)"
MODEL_FILE = f"{NAME}.pt"
META_FILE = f"{NAME}.json"
ONNX_FILE = f"{NAME}.onnx"
SCORES_FILE = f"scores_{NAME}.parquet"
SUMMARY_FILE = "train_summary.json"
METRICS_FILE = "metrics.json"
IGNORE = -100  # the target of a position that was not hidden: no loss there
SORT_CHUNK = 32  # batches drawn together, then sorted by length (less padding)


@dataclass(frozen=True)
class LogBERTSettings:
    """Every LogBERT-lite setting. The notebook can override them (``LOGAD_LOGBERT_SETTINGS``)."""

    d_model: int = 128  # width of each token's vector
    heads: int = 4  # attention heads; d_model must divide by it
    layers: int = 4
    ff_dim: int = 256  # hidden width of each block's feed-forward part
    dropout: float = 0.1
    max_len: int = 512  # longest session, end token included (HDFS_v1: 299)
    mask_ratio: float = 0.3  # share of templates hidden per session in training
    epochs: int = 20
    samples_per_epoch: int = 65_536  # sessions drawn per epoch, as often as they occur
    batch_size: int = 256
    learning_rate: float = 0.001  # AdamW; warm-up, then cosine decay to 0
    weight_decay: float = 0.01
    top_g_grid: tuple[int, ...] = (1, 2, 3, 5, 7, 9)  # g candidates, chosen on validation AP
    seed: int = 0

    def __post_init__(self) -> None:
        for name in ("d_model", "heads", "layers", "ff_dim", "epochs", "batch_size"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.d_model % self.heads:
            raise ValueError("d_model must be divisible by heads")
        if not 0.0 < self.mask_ratio < 1.0:
            raise ValueError("mask_ratio must be between 0 and 1")
        if self.samples_per_epoch < 1 or self.max_len < 2:
            raise ValueError("samples_per_epoch must be >= 1 and max_len >= 2")
        if not self.top_g_grid or min(self.top_g_grid) < 1:
            raise ValueError("top_g_grid needs at least one g, each >= 1")

    @classmethod
    def from_mapping(cls, settings: Mapping[str, Any] | None) -> LogBERTSettings:
        """From a dict (JSON). An unknown key raises, so a typo cannot pass silently."""
        values = dict(settings or {})
        unknown = sorted(set(values) - {f.name for f in fields(cls)})
        if unknown:
            raise ValueError(f"unknown logbert settings: {unknown}")
        if "top_g_grid" in values:
            values["top_g_grid"] = tuple(values["top_g_grid"])
        return cls(**values)

    def as_dict(self) -> dict[str, Any]:
        """Plain JSON values (the grid as a list)."""
        return {**asdict(self), "top_g_grid": list(self.top_g_grid)}


# ---------------------------------------------------------------- the network


class Block(nn.Module):
    """One pre-norm transformer encoder block.

    Attention is written out (matrix products and a softmax) rather than taken from
    ``nn.MultiheadAttention``, so the ONNX export is a plain graph of standard operators.
    """

    def __init__(self, d_model: int, heads: int, ff_dim: int, dropout: float) -> None:
        super().__init__()
        self.heads = heads
        self.norm1 = nn.LayerNorm(d_model)
        self.qkv = nn.Linear(d_model, 3 * d_model)
        self.proj = nn.Linear(d_model, d_model)
        self.norm2 = nn.LayerNorm(d_model)
        self.ff = nn.Sequential(nn.Linear(d_model, ff_dim), nn.GELU(), nn.Linear(ff_dim, d_model))
        self.drop = nn.Dropout(dropout)

    def forward(self, x: Tensor, key_bias: Tensor) -> Tensor:
        """``x``: (batch, length, d_model). ``key_bias``: (batch, 1, 1, length), 0 or -1e9."""
        b, n, d = x.shape
        head_dim = d // self.heads
        qkv = self.qkv(self.norm1(x)).reshape(b, n, 3, self.heads, head_dim)
        q, k, v = qkv.permute(2, 0, 3, 1, 4).unbind(0)  # each (batch, heads, length, head_dim)
        weights = torch.softmax((q @ k.transpose(-2, -1)) / math.sqrt(head_dim) + key_bias, dim=-1)
        attended = (self.drop(weights) @ v).transpose(1, 2).reshape(b, n, d)
        x = x + self.drop(self.proj(attended))
        out: Tensor = x + self.drop(self.ff(self.norm2(x)))
        return out


class LogBERTNet(nn.Module):
    """Tokens (MASK where hidden, PAD after the end) -> a guess for every position."""

    def __init__(self, vocab: Vocabulary, settings: LogBERTSettings) -> None:
        super().__init__()
        self.mask_token = vocab.size  # an input only: the model never guesses it
        self.embedding = nn.Embedding(vocab.size + 1, settings.d_model, padding_idx=PAD)
        self.position = nn.Embedding(settings.max_len, settings.d_model)
        self.blocks = nn.ModuleList(
            Block(settings.d_model, settings.heads, settings.ff_dim, settings.dropout)
            for _ in range(settings.layers)
        )
        self.norm = nn.LayerNorm(settings.d_model)
        self.head = nn.Linear(settings.d_model, vocab.size)

    def forward(self, tokens: Tensor) -> Tensor:
        """(batch, length) tokens -> (batch, length, vocab size) logits."""
        positions = torch.arange(tokens.shape[1], device=tokens.device)
        x = self.embedding(tokens) + self.position(positions)
        # No position looks at padding: a large negative number before the softmax.
        key_bias = (tokens == PAD).to(x.dtype)[:, None, None, :] * -1e9
        for block in self.blocks:
            x = block(x, key_bias)
        logits: Tensor = self.head(self.norm(x))
        return logits


# ---------------------------------------------------------------- training


def mask_batch(
    sequences: Sequence[Tokens], rng: np.random.Generator, ratio: float, mask: int
) -> tuple[Tokens, Tokens]:
    """Hide about ``ratio`` of each session's tokens, at least one.

    Returns the model's inputs (MASK where hidden, PAD after the end) and the
    targets (the hidden token; IGNORE everywhere else).
    """
    length = max(len(s) for s in sequences)
    inputs = np.full((len(sequences), length), PAD, dtype=np.int64)
    targets = np.full((len(sequences), length), IGNORE, dtype=np.int64)
    for row, tokens in enumerate(sequences):
        hidden = rng.random(len(tokens)) < ratio
        if not hidden.any():
            hidden[rng.integers(len(tokens))] = True
        inputs[row, : len(tokens)] = np.where(hidden, mask, tokens)
        targets[row, : len(tokens)] = np.where(hidden, tokens, IGNORE)
    return inputs, targets


def length_batches(
    picks: Tokens, lengths: Tokens, batch_size: int, rng: np.random.Generator
) -> list[Tokens]:
    """Batches of sessions of similar length, in random order.

    Each batch is padded to its longest session, so mixing a 300-template session
    with 20-template ones wastes most of the work. Sorting only within chunks of
    ``SORT_CHUNK`` batches keeps the batches random from epoch to epoch.
    """
    batches: list[Tokens] = []
    chunk = batch_size * SORT_CHUNK
    for start in range(0, len(picks), chunk):
        part = picks[start : start + chunk]
        part = part[np.argsort(lengths[part], kind="stable")]
        batches += [part[i : i + batch_size] for i in range(0, len(part), batch_size)]
    return [batches[i] for i in rng.permutation(len(batches))]


def warmup_cosine(total_steps: int) -> Callable[[int], float]:
    """Learning-rate factor: linear warm-up over 5 % of the steps, then a cosine down to 0."""
    warmup = max(1, total_steps // 20)

    def factor(step: int) -> float:
        if step < warmup:
            return (step + 1) / warmup
        progress = min(1.0, (step - warmup) / max(1, total_steps - warmup))
        return 0.5 * (1 + math.cos(math.pi * progress))

    return factor


def fit(
    sequences: Sequence[Tokens],
    counts: Sequence[int],
    vocab: Vocabulary,
    settings: LogBERTSettings,
    device: str = "cpu",
) -> tuple[LogBERTNet, list[float]]:
    """Masked-template training on the distinct sessions, each drawn as often as it occurs.

    Returns the model (in eval mode, on the CPU) and the mean loss of each epoch.
    Seeded: on a CPU a re-run gives the same model; GPU kernels may round differently.
    """
    torch.manual_seed(settings.seed)
    rng = np.random.default_rng(settings.seed)
    model = LogBERTNet(vocab, settings).to(device)
    optimizer = torch.optim.AdamW(
        model.parameters(), lr=settings.learning_rate, weight_decay=settings.weight_decay
    )
    steps = settings.epochs * math.ceil(settings.samples_per_epoch / settings.batch_size)
    schedule = torch.optim.lr_scheduler.LambdaLR(optimizer, warmup_cosine(steps))
    share = np.asarray(counts, dtype=np.float64) / float(np.sum(counts))
    lengths = np.array([len(s) for s in sequences], dtype=np.int64)
    losses: list[float] = []
    model.train()
    for epoch in range(settings.epochs):
        picks = rng.choice(len(sequences), size=settings.samples_per_epoch, p=share)
        batches = length_batches(picks, lengths, settings.batch_size, rng)
        total = 0.0
        for batch in batches:
            inputs, targets = mask_batch(
                [sequences[i] for i in batch], rng, settings.mask_ratio, model.mask_token
            )
            logits: Tensor = model(torch.from_numpy(inputs).to(device))
            loss = functional.cross_entropy(
                logits.reshape(-1, vocab.size),
                torch.from_numpy(targets).to(device).reshape(-1),
                ignore_index=IGNORE,
            )
            optimizer.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            schedule.step()
            total += float(loss.detach())
        losses.append(round(total / len(batches), 6))
        log.info("epoch %d/%d: loss %.4f", epoch + 1, settings.epochs, losses[-1])
    model.eval()
    return model.cpu(), losses


# ---------------------------------------------------------------- scoring


def logits_of(model: LogBERTNet, tokens: Tokens) -> npt.NDArray[np.float32]:
    """The model's guesses for a batch of sessions (on the CPU), without gradients."""
    model.eval()
    with torch.inference_mode():
        out: Tensor = model(torch.from_numpy(np.ascontiguousarray(tokens)))
    return out.numpy()


def score_ranks(
    model: LogBERTNet, vocab: Vocabulary, sequences: Sequence[Sequence[int]], max_len: int
) -> tuple[Tokens, Tokens]:
    """Rank of every hidden position, and its session's index (``sequences.masked_ranks``)."""
    return masked_ranks(lambda t: logits_of(model, t), vocab, sequences, model.mask_token, max_len)


def score_sequences(
    model: LogBERTNet,
    vocab: Vocabulary,
    sequences: Sequence[Sequence[int]],
    max_len: int,
    top_g: int,
) -> Floats:
    """Each session's score: how many hidden templates were outside the top ``top_g`` guesses."""
    ranks_, owners = score_ranks(model, vocab, sequences, max_len)
    return count_misses(ranks_, owners, len(sequences), top_g)


def choose_top_g(
    ranks_: Tokens,
    owners: Tokens,
    n_sequences: int,
    val_rows: Tokens,
    val_labels: npt.NDArray[np.bool_],
    grid: Sequence[int],
) -> tuple[int, dict[int, float]]:
    """The g with the best validation AP (on a tie, the smaller g), and the AP of each g.

    ``val_rows``: for each validation session, the index of its distinct sequence.
    """
    by_g: dict[int, float] = {}
    for g in grid:
        scores = count_misses(ranks_, owners, n_sequences, g)[val_rows]
        by_g[g] = round(float(average_precision_score(val_labels, scores)), 4)
    best = max(by_g.values())
    return min(g for g, ap in by_g.items() if ap == best), by_g


# ---------------------------------------------------------------- saving and loading


def save(
    out_dir: Path,
    model: LogBERTNet,
    vocab: Vocabulary,
    settings: LogBERTSettings,
    top_g: int,
    training: Mapping[str, Any],
) -> None:
    """``logbert.pt`` (weights only) and ``logbert.json`` (what is needed to use them)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), out_dir / MODEL_FILE)
    write_json(
        out_dir / META_FILE,
        {
            "model": NAME,
            "settings": settings.as_dict(),
            "top_g": top_g,
            "vocabulary": {"templates": list(vocab.templates), "end_token": vocab.end_token},
            "training": dict(training),
        },
    )


def load(model_dir: Path) -> tuple[LogBERTNet, Vocabulary, LogBERTSettings, int]:
    """The model ``save`` wrote, on the CPU. ``weights_only`` refuses anything but tensors."""
    meta = json.loads((model_dir / META_FILE).read_text(encoding="utf-8"))
    settings = LogBERTSettings.from_mapping(meta["settings"])
    vocab = Vocabulary(tuple(meta["vocabulary"]["templates"]), meta["vocabulary"]["end_token"])
    model = LogBERTNet(vocab, settings)
    model.load_state_dict(torch.load(model_dir / MODEL_FILE, weights_only=True))
    model.eval()
    return model, vocab, settings, int(meta["top_g"])


# ---------------------------------------------------------------- the whole job


def logad_source() -> str:
    """Which code trained the model: the Git commit pip installed, or "local checkout".

    A local install's path is left out: it would show this machine's folders.
    """
    try:
        direct = importlib.metadata.distribution("logad").read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
    info = json.loads(direct or "{}")
    commit = info.get("vcs_info", {}).get("commit_id")
    return f"{info['url']}@{commit}" if commit else "local checkout"


def environment(device: str) -> dict[str, str]:
    """Where the model was trained (no host name or user details)."""
    on_gpu = device.startswith("cuda") and torch.cuda.is_available()
    return {
        "device": device,
        "gpu": torch.cuda.get_device_name(torch.device(device)) if on_gpu else "none",
        "torch": torch.__version__,
        "python": platform.python_version(),
        "logad": logad_source(),
    }


def train_logbert_hdfs(
    sessions_path: Path,
    out_dir: Path,
    settings: Mapping[str, Any] | None = None,
    device: str = "cpu",
) -> TrainResult:
    """The sessions file -> ``logbert.pt``, ``logbert.json``, ``train_summary.json`` and
    ``scores_logbert.parquet`` (session_id, split, score_logbert) in ``out_dir``.

    Needs labels for train and validation only. The Kaggle file
    (``logad kaggle-bundle``) has none for test: test is measured on the laptop,
    once (ADR 0005).
    """
    config = LogBERTSettings.from_mapping(settings)
    sessions = pl.read_parquet(sessions_path)
    normal = sessions.filter((pl.col("split") == "train") & ~pl.col("is_anomaly"))
    distinct = normal.group_by("template_ids", maintain_order=True).agg(pl.len().alias("n"))
    vocab = Vocabulary.from_sequences(distinct["template_ids"].to_list(), end_token=True)
    train_tokens = [
        with_end(vocab.encode(s), vocab.end, config.max_len)
        for s in distinct["template_ids"].to_list()
    ]
    log.info(
        "%s normal training sessions, %s distinct; vocabulary %d; training on %s",
        f"{normal.height:,}",
        f"{distinct.height:,}",
        vocab.size,
        device,
    )

    started = time.perf_counter()
    model, losses = fit(train_tokens, distinct["n"].to_list(), vocab, config, device)
    fit_seconds = time.perf_counter() - started

    scored = sessions.filter(pl.col("split").is_in(SCORED_SPLITS))
    to_score = scored.select("template_ids").unique(maintain_order=True).with_row_index("row")
    started = time.perf_counter()
    ranks_, owners = score_ranks(model, vocab, to_score["template_ids"].to_list(), config.max_len)
    score_seconds = time.perf_counter() - started
    rows = scored.join(to_score, on="template_ids", how="left", maintain_order="left")
    val = rows.filter(pl.col("split") == "val")
    top_g, ap_by_g = choose_top_g(
        ranks_,
        owners,
        to_score.height,
        val["row"].to_numpy(),
        val["is_anomaly"].to_numpy(),
        config.top_g_grid,
    )
    misses = count_misses(ranks_, owners, to_score.height, top_g)
    scores = rows.select(
        "session_id", "split", pl.Series(f"score_{NAME}", misses[rows["row"].to_numpy()])
    )

    result = TrainResult(
        model=NAME,
        title=TITLE,
        supervised=False,
        train_sessions=normal.height,
        fit_seconds=round(fit_seconds, 2),
        default_threshold=0.5,  # any hidden template outside the top g
        default_rule=f"a hidden template outside the top {top_g} guesses",
        val_average_precision=ap_by_g[top_g],
        params={**config.as_dict(), "top_g": top_g},
    )
    save(
        out_dir,
        model,
        vocab,
        config,
        top_g,
        {
            "sessions": normal.height,
            "distinct_sequences": distinct.height,
            "loss_by_epoch": losses,
            "score_seconds": round(score_seconds, 2),
            "val_average_precision_by_g": {str(g): ap for g, ap in ap_by_g.items()},
            **environment(device),
        },
    )
    write_json(out_dir / SUMMARY_FILE, [asdict(result)])
    scores.write_parquet(out_dir / SCORES_FILE, compression="zstd")
    log.info(
        "%s: g = %d, val AP %.4f; fitted in %.0f s, scored in %.0f s",
        NAME,
        top_g,
        ap_by_g[top_g],
        fit_seconds,
        score_seconds,
    )
    return result


def run(
    sessions_path: Path,
    out_dir: Path,
    settings: Mapping[str, Any] | None = None,
    device: str = "cpu",
) -> dict[str, Any]:
    """What the Kaggle notebook runs: train, score, export to ONNX, check the export.

    Writes everything to ``out_dir``, ``metrics.json`` last. Raises ``ParityError``
    (after writing it) if ONNX Runtime does not give PyTorch's answers.
    """
    from logad.export import ParityError, export_logbert, logbert_parity  # onnx: at call time

    result = train_logbert_hdfs(sessions_path, out_dir, settings, device)
    onnx_path = out_dir / ONNX_FILE
    export_logbert(out_dir, onnx_path)
    distinct: list[list[int]] = (
        pl.read_parquet(sessions_path)
        .filter(pl.col("split").is_in(SCORED_SPLITS))["template_ids"]
        .unique(maintain_order=True)
        .to_list()
    )
    parity = logbert_parity(out_dir, onnx_path, distinct)
    training = json.loads((out_dir / META_FILE).read_text(encoding="utf-8"))["training"]
    metrics = {
        "model": NAME,
        "top_g": result.params["top_g"],
        "val_average_precision": result.val_average_precision,
        "val_average_precision_by_g": training["val_average_precision_by_g"],
        "train_sessions": result.train_sessions,
        "fit_seconds": result.fit_seconds,
        "score_seconds": training["score_seconds"],
        "final_loss": training["loss_by_epoch"][-1],
        "environment": environment(device),
        "parity": parity.report(),
        "bytes": {"pt": (out_dir / MODEL_FILE).stat().st_size, "onnx": onnx_path.stat().st_size},
    }
    write_json(out_dir / METRICS_FILE, metrics)
    if not parity.passed:
        raise ParityError(f"ONNX output differs from PyTorch's; see {out_dir / METRICS_FILE}")
    return metrics
