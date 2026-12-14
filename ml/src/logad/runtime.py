"""Run the exported models with ONNX Runtime: NumPy and onnxruntime only (ADR 0010).

This is what a service imports to score sessions. It needs neither PyTorch nor
scikit-learn. Each ``.onnx`` file carries what is needed to use it in its metadata
(``logad.*`` keys): the vocabulary, the window, the feature names and the model's
own threshold. A file and its settings cannot drift apart.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

import numpy as np
import numpy.typing as npt
import onnxruntime as ort

from logad.sequences import (
    Floats,
    Tokens,
    Vocabulary,
    count_misses,
    masked_ranks,
    score_sessions,
)

FORMAT = "1"  # version of the logad.* metadata layout
PREFIX = "logad."


def inference_session(path: Path, threads: int = 1) -> ort.InferenceSession:
    """An ONNX Runtime session on the CPU.

    ``threads=1`` by default: a service scores a few windows at a time, where
    threads cost more than they help, and several replicas share a small node.
    """
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.log_severity_level = 3  # errors only
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def read_metadata(session: ort.InferenceSession) -> dict[str, str]:
    """The ``logad.*`` metadata of a loaded model, without the prefix."""
    props: Mapping[str, str] = session.get_modelmeta().custom_metadata_map
    meta = {k.removeprefix(PREFIX): v for k, v in props.items() if k.startswith(PREFIX)}
    if meta.get("format") != FORMAT:
        raise ValueError(f"not a logad model file (format {meta.get('format')!r}, need {FORMAT})")
    return meta


class DeepLogRuntime:
    """DeepLog from ``deeplog.onnx``: the same scores as the PyTorch model."""

    def __init__(self, path: Path, threads: int = 1) -> None:
        self.session = inference_session(path, threads)
        meta = read_metadata(self.session)
        if meta["model"] != "deeplog":
            raise ValueError(f"{path}: a {meta['model']} model, not deeplog")
        self.window = int(meta["window"])
        self.top_g = int(meta["top_g"])
        self.default_threshold = float(meta["default_threshold"])
        self.vocab = Vocabulary(tuple(json.loads(meta["templates"])), json.loads(meta["end_token"]))
        self._input = self.session.get_inputs()[0].name

    def logits(self, contexts: Tokens) -> npt.NDArray[np.float32]:
        """(windows, window) tokens -> (windows, vocab size) logits."""
        out = self.session.run(None, {self._input: np.ascontiguousarray(contexts, np.int64)})
        return np.asarray(out[0], dtype=np.float32)

    def score(self, sequences: Sequence[Sequence[int]]) -> Floats:
        """Each session's score: the worst rank of a template that really came next."""
        return score_sessions(self.logits, self.vocab, sequences, self.window)


class LogBERTRuntime:
    """LogBERT-lite from ``logbert.onnx``: the same scores as the PyTorch model."""

    def __init__(self, path: Path, threads: int = 1) -> None:
        self.session = inference_session(path, threads)
        meta = read_metadata(self.session)
        if meta["model"] != "logbert":
            raise ValueError(f"{path}: a {meta['model']} model, not logbert")
        self.top_g = int(meta["top_g"])
        self.max_len = int(meta["max_len"])
        self.default_threshold = float(meta["default_threshold"])
        self.vocab = Vocabulary(tuple(json.loads(meta["templates"])), json.loads(meta["end_token"]))
        self.mask_token = int(meta["mask_token"])
        if self.mask_token != self.vocab.size:
            raise ValueError(f"{path}: mask token {self.mask_token}, expected {self.vocab.size}")
        self._input = self.session.get_inputs()[0].name

    def logits(self, tokens: Tokens) -> npt.NDArray[np.float32]:
        """(sessions, length) tokens -> (sessions, length, vocab size) logits."""
        out = self.session.run(None, {self._input: np.ascontiguousarray(tokens, np.int64)})
        return np.asarray(out[0], dtype=np.float32)

    def score(self, sequences: Sequence[Sequence[int]]) -> Floats:
        """Each session's score: hidden templates outside the top ``top_g`` guesses."""
        ranks_, owners = masked_ranks(
            self.logits, self.vocab, sequences, self.mask_token, self.max_len
        )
        return count_misses(ranks_, owners, len(sequences), self.top_g)


class PCARuntime:
    """The PCA residual model from ``pca.onnx``: event counts in, squared residual out."""

    def __init__(self, path: Path, threads: int = 1) -> None:
        self.session = inference_session(path, threads)
        meta = read_metadata(self.session)
        if meta["model"] != "pca":
            raise ValueError(f"{path}: a {meta['model']} model, not pca")
        self.features: list[str] = json.loads(meta["features"])
        self.default_threshold = float(meta["default_threshold"])
        self._input = self.session.get_inputs()[0].name
        self._column = {int(n[1:]): i for i, n in enumerate(self.features) if n.startswith("T")}
        self._oov = self.features.index("OOV") if "OOV" in self.features else None

    def counts(self, sequences: Sequence[Sequence[int]]) -> Floats:
        """Template-ID sequences -> the count matrix the model was trained on.

        The same columns as ``features.parquet``: one per training template, and
        OOV for templates never seen in training (dropped if the model has none).
        """
        matrix = np.zeros((len(sequences), len(self.features)), dtype=np.float64)
        for row, sequence in enumerate(sequences):
            for template in sequence:
                column = self._column.get(int(template), self._oov)
                if column is not None:
                    matrix[row, column] += 1
        return matrix

    def score_counts(self, counts: Floats) -> Floats:
        """One score per row of a count matrix (higher = more anomalous)."""
        out = self.session.run(None, {self._input: np.ascontiguousarray(counts, np.float64)})
        return np.asarray(out[0], dtype=np.float64)

    def score(self, sequences: Sequence[Sequence[int]]) -> Floats:
        return self.score_counts(self.counts(sequences))


class Detector(Protocol):
    """What a service needs from any exported model: template sequences in, scores out."""

    default_threshold: float

    def score(self, sequences: Sequence[Sequence[int]]) -> Floats: ...


def load_detector(path: Path, threads: int = 1) -> Detector:
    """Load any exported model; its metadata says which kind it is."""
    kind = read_metadata(inference_session(path, threads))["model"]
    loaders: dict[str, type[DeepLogRuntime] | type[LogBERTRuntime] | type[PCARuntime]] = {
        "deeplog": DeepLogRuntime,
        "logbert": LogBERTRuntime,
        "pca": PCARuntime,
    }
    if kind not in loaders:
        raise ValueError(f"{path}: no runtime for a {kind!r} model")
    return loaders[kind](path, threads)
