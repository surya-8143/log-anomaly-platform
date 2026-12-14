"""How long one call to each model takes: the original framework against ONNX Runtime.

Only the model call is timed: the same windows or count vectors go in, and the
NumPy work around it (windows, ranks) is the same for both, so it is left out.

- **Threads:** one, for both frameworks. A service scores a few windows at a time
  and shares a small node with other services, so one thread is the realistic case
  (and the fair one: both get the same CPU).
- **Cases:**
  - one window: a new log line arrives in a live stream;
  - one session: the median validation session, scored at once;
  - a batch of 1,024: bulk scoring.
- **Models:** PCA and DeepLog (original and ONNX Runtime); LogBERT-lite too, once
  ``task ml:import-external`` has put it in place (one session: every position
  hidden once, in one call); Isolation Forest and the logistic regression with
  scikit-learn only, as they are not exported.
- **Numbers:** the median (p50) and 95th percentile (p95) of many calls, after a
  warm-up. Timings depend on the machine and its load (on battery, the laptop
  runs at about half speed), so the setup is recorded with them.

Needs the ``train`` extra (PyTorch) for the PyTorch side.
"""

from __future__ import annotations

import gc
import logging
import platform
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import polars as pl

from logad.files import write_json
from logad.models.base import AnomalyScorer
from logad.runtime import DeepLogRuntime, LogBERTRuntime, PCARuntime
from logad.sequences import Floats, Tokens, stack_windows, with_end

log = logging.getLogger(__name__)

BATCH = 1024
WARMUP_CALLS = 50
#: Trained by the baseline stage next to pca.joblib, never exported: scikit-learn only.
SKLEARN_ONLY = ("iforest", "logreg_reference")


@dataclass(frozen=True)
class Timing:
    model: str
    runtime: str  # PyTorch, scikit-learn or ONNX Runtime
    case: str
    items: int  # windows (DeepLog) or sessions (PCA) per call
    calls: int
    p50_ms: float
    p95_ms: float

    @property
    def per_item_us(self) -> float:
        return 1000 * self.p50_ms / self.items


def time_calls(call: Callable[[], object], calls: int, warmup: int | None = None) -> Floats:
    """Seconds per call, ``calls`` times, after ``warmup`` untimed calls. GC is off meanwhile."""
    for _ in range(WARMUP_CALLS if warmup is None else warmup):
        call()
    durations = np.empty(calls, dtype=np.float64)
    gc_was_on = gc.isenabled()
    gc.disable()
    try:
        for i in range(calls):
            started = time.perf_counter_ns()
            call()
            durations[i] = (time.perf_counter_ns() - started) / 1e9
    finally:
        if gc_was_on:
            gc.enable()
    return durations


def _timing(model: str, runtime: str, case: str, items: int, durations: Floats) -> Timing:
    p50, p95 = np.percentile(durations, [50, 95]) * 1000
    return Timing(model, runtime, case, items, len(durations), _round(p50), _round(p95))


def _round(value: float) -> float:
    return float(f"{value:.3g}")


@contextmanager
def _torch_threads(threads: int) -> Iterator[None]:
    import torch

    before = torch.get_num_threads()
    torch.set_num_threads(threads)
    try:
        yield
    finally:
        torch.set_num_threads(before)


def _calls_for(items: int) -> int:
    return 2000 if items < 100 else 200


def bench_deeplog(
    model_dir: Path, onnx_path: Path, contexts: Tokens, session_windows: int
) -> list[Timing]:
    """PyTorch against ONNX Runtime on real windows, one thread each."""
    import torch

    from logad.deeplog import load

    model, _, _ = load(model_dir)
    runtime = DeepLogRuntime(onnx_path, threads=1)
    cases = [
        ("one window (a new log line)", contexts[:1]),
        (f"one session ({session_windows} windows)", contexts[:session_windows]),
        (f"batch of {BATCH:,} windows", contexts[:BATCH]),
    ]
    timings = []
    with _torch_threads(1), torch.inference_mode():
        for case, batch in cases:
            tensor = torch.from_numpy(np.ascontiguousarray(batch))
            calls = _calls_for(len(batch))
            for name, call in (
                ("PyTorch", lambda t=tensor: model(t)),
                ("ONNX Runtime", lambda b=batch: runtime.logits(b)),
            ):
                timings.append(_timing("deeplog", name, case, len(batch), time_calls(call, calls)))
    return timings


def bench_pca(model_path: Path, onnx_path: Path, counts: Floats) -> list[Timing]:
    """scikit-learn (the trained model's own score) against ONNX Runtime, one thread each."""
    model = joblib.load(model_path)  # pickle: only files this pipeline wrote
    runtime = PCARuntime(onnx_path, threads=1)
    timings = []
    for case, batch in (
        ("one session", counts[:1]),
        (f"batch of {BATCH:,} sessions", counts[:BATCH]),
    ):
        calls = _calls_for(len(batch))
        for name, call in (
            ("scikit-learn", lambda b=batch: model.score(b)),
            ("ONNX Runtime", lambda b=batch: runtime.score_counts(b)),
        ):
            timings.append(_timing("pca", name, case, len(batch), time_calls(call, calls)))
    return timings


def bench_sklearn(name: str, model_path: Path, counts: Floats) -> list[Timing]:
    """A model that is not exported: its scikit-learn score on PCA's count vectors."""
    model: AnomalyScorer = joblib.load(model_path)  # pickle: only files this pipeline wrote
    timings = []
    for case, batch in (
        ("one session", counts[:1]),
        (f"batch of {BATCH:,} sessions", counts[:BATCH]),
    ):
        durations = time_calls(partial(model.score, batch), _calls_for(len(batch)))
        timings.append(_timing(name, "scikit-learn", case, len(batch), durations))
    return timings


def masked_inputs(tokens: Tokens, mask: int) -> Tokens:
    """One session as LogBERT scores it: row k is the session with position k hidden."""
    batch = np.tile(tokens, (len(tokens), 1))
    batch[np.arange(len(tokens)), np.arange(len(tokens))] = mask
    return batch


def bench_logbert(model_dir: Path, onnx_path: Path, session: Sequence[int]) -> list[Timing]:
    """PyTorch against ONNX Runtime on one session's masked inputs, one thread each."""
    import torch

    from logad.logbert import load

    model, vocab, settings, _ = load(model_dir)
    runtime = LogBERTRuntime(onnx_path, threads=1)
    batch = masked_inputs(
        with_end(vocab.encode(session), vocab.end, settings.max_len), model.mask_token
    )
    case = f"one session ({len(batch)} masked inputs)"
    tensor = torch.from_numpy(batch)
    calls = _calls_for(len(batch))
    timings = []
    with _torch_threads(1), torch.inference_mode():
        for name, call in (
            ("PyTorch", lambda: model(tensor)),
            ("ONNX Runtime", lambda: runtime.logits(batch)),
        ):
            timings.append(_timing("logbert", name, case, len(batch), time_calls(call, calls)))
    return timings


def setup_info() -> dict[str, Any]:
    """What the numbers depend on (no host name or user details)."""
    return {
        "threads": 1,
        "processor": platform.processor() or platform.machine(),
        "system": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "versions": {p: version(p) for p in ("torch", "onnxruntime", "scikit-learn", "numpy")},
    }


def bench_hdfs(
    pca_path: Path,
    deeplog_dir: Path,
    onnx_dir: Path,
    sessions_path: Path,
    out_path: Path,
    seed: int = 0,
    logbert_dir: Path | None = None,
) -> dict[str, Any]:
    """Time every model there is on validation sessions; write the results to ``out_path``.

    The scikit-learn-only models are timed when their files sit next to ``pca_path``;
    LogBERT-lite when ``logbert_dir`` holds an imported model.
    """
    sessions = pl.read_parquet(sessions_path).filter(pl.col("split") == "val")
    sample = sessions.sample(n=min(BATCH, sessions.height), seed=seed, shuffle=True)
    lengths = sessions["length"].to_numpy()
    median_session = sessions["template_ids"][int(np.argmin(np.abs(lengths - np.median(lengths))))]
    sequences: list[list[int]] = [median_session.to_list(), *sample["template_ids"].to_list()]

    deeplog = DeepLogRuntime(onnx_dir / "deeplog.onnx")
    contexts, _, _ = stack_windows(
        [deeplog.vocab.encode(s) for s in sequences], deeplog.window, deeplog.vocab.end
    )
    session_windows = len(median_session) + int(deeplog.vocab.end_token)
    pca = PCARuntime(onnx_dir / "pca.onnx")
    counts = pca.counts(sequences)

    timings = [
        *bench_deeplog(deeplog_dir, onnx_dir / "deeplog.onnx", contexts, session_windows),
        *bench_pca(pca_path, onnx_dir / "pca.onnx", counts),
    ]
    files = [
        deeplog_dir / "deeplog.pt",
        onnx_dir / "deeplog.onnx",
        pca_path,
        onnx_dir / "pca.onnx",
    ]
    for name in SKLEARN_ONLY:
        path = pca_path.with_name(f"{name}.joblib")
        if path.is_file():
            timings += bench_sklearn(name, path, counts)
            files.append(path)
    if logbert_dir is not None and (logbert_dir / "logbert.onnx").is_file():
        timings += bench_logbert(logbert_dir, logbert_dir / "logbert.onnx", sequences[0])
        files += [logbert_dir / "logbert.pt", logbert_dir / "logbert.onnx"]
    result = {
        "setup": setup_info(),
        "timings": [{**asdict(t), "per_item_us": _round(t.per_item_us)} for t in timings],
        "sizes_bytes": {path.name: path.stat().st_size for path in files},
    }
    write_json(out_path, result)
    return result
