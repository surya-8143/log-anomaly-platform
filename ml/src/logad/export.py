"""Export the models to ONNX and check that ONNX Runtime gives the same answers (ADR 0010).

- **DeepLog**: PyTorch's exporter (``torch.onnx.export``, the ``torch.export``-based
  path) turns the LSTM into a graph with ONNX's own ``LSTM`` operator.
- **LogBERT-lite**: the same exporter; the transformer becomes plain matrix products,
  softmax and layer norms. Both the number of sessions and their length vary per call.
- **PCA residual**: its score is four matrix steps (weight, centre, project out the
  normal subspace, squared length), so the graph is written by hand with
  ``onnx.helper``. It works in float64, like the NumPy code it replaces.

Both files carry their settings as ``logad.*`` metadata (``logad.runtime`` reads
them), and lose the exporter's per-node debug data: stack traces with this
machine's file paths, which would also make the bytes differ between machines.

The parity check runs both versions of each model on every validation and test
session. Exporting fails if they disagree beyond a small tolerance.

Needs the ``train`` extra (PyTorch, onnx, onnxscript); scoring an exported file
needs only onnxruntime.
"""

from __future__ import annotations

import json
import logging
import warnings
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import numpy.typing as npt
import onnx
import polars as pl
from onnx import TensorProto, helper, numpy_helper

from logad.features import feature_matrix
from logad.files import write_json
from logad.models.pca import PCAResidual, Surcharge
from logad.runtime import FORMAT, PREFIX, DeepLogRuntime, LogBERTRuntime, PCARuntime
from logad.sequences import Floats, Tokens
from logad.train import SCORED_SPLITS

log = logging.getLogger(__name__)

OPSET = 20  # what PyTorch's exporter writes; ONNX Runtime 1.32 runs up to 23
IR_VERSION = 10  # the file format version that goes with opset 20

#: Largest difference allowed between PyTorch and ONNX Runtime logits (float32).
LOGIT_TOLERANCE = 1e-4
#: Largest relative difference allowed between NumPy and ONNX Runtime PCA scores (float64).
PCA_TOLERANCE = 1e-9


class ParityError(RuntimeError):
    """The exported model does not give the same answers as the original."""


def _set_metadata(proto: onnx.ModelProto, values: Mapping[str, Any]) -> None:
    """Replace the model's metadata with ``logad.*`` keys; non-strings are stored as JSON."""
    del proto.metadata_props[:]
    for key, value in {"format": FORMAT, **values}.items():
        text = value if isinstance(value, str) else json.dumps(value)
        proto.metadata_props.add(key=f"{PREFIX}{key}", value=text)


def _strip_node_metadata(proto: onnx.ModelProto) -> None:
    """Drop the exporter's per-node debug data (stack traces with local file paths)."""
    graphs = [proto.graph, *(f for f in proto.functions)]
    for graph in graphs:
        for node in graph.node:
            del node.metadata_props[:]
            node.doc_string = ""


def save_onnx(proto: onnx.ModelProto, path: Path) -> None:
    """Check the graph fully, then write it (folders made as needed)."""
    onnx.checker.check_model(proto, full_check=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(proto, path)


#: Warnings PyTorch's exporter raises about its own internals; the parity check covers them.
_EXPORTER_NOISE = (
    (FutureWarning, r"_check_is_size will be removed"),  # PyTorch's generated code
    (UserWarning, r"The tensor attributes self\.lstm\._flat_weights"),  # nn.LSTM internals
)


@contextmanager
def _quiet_exporter() -> Iterator[None]:
    """Hide the exporter's chatter: notes about torchvision (not needed here), the graph
    optimizer's notes on each step, and warnings about PyTorch's own internals.
    Errors, and any other warning, still show."""
    loggers = [logging.getLogger(name) for name in ("torch.onnx", "onnxscript", "onnx_ir")]
    before = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.ERROR)
    try:
        with warnings.catch_warnings():
            for category, message in _EXPORTER_NOISE:
                warnings.filterwarnings("ignore", message=message, category=category)
            yield
    finally:
        for logger, level in zip(loggers, before, strict=True):
            logger.setLevel(level)


# ---------------------------------------------------------------- DeepLog


def export_deeplog(model_dir: Path, path: Path) -> None:
    """``deeplog.pt`` + ``deeplog.json`` -> ``deeplog.onnx`` (any number of windows per call)."""
    import torch

    from logad.deeplog import NAME, TITLE, load

    model, vocab, settings = load(model_dir)
    example = torch.zeros((2, settings.window), dtype=torch.int64)
    with _quiet_exporter():
        program = torch.onnx.export(
            model,
            (example,),
            dynamo=True,
            verbose=False,
            input_names=["contexts"],
            output_names=["logits"],
            dynamic_shapes={"contexts": {0: torch.export.Dim("windows")}},
        )
    if program is None:  # only for the old exporter, which writes to a file itself
        raise RuntimeError("torch.onnx.export returned no program")
    proto = program.model_proto
    _strip_node_metadata(proto)
    _set_metadata(
        proto,
        {
            "model": NAME,
            "title": TITLE,
            "window": settings.window,
            "top_g": settings.top_g,
            "default_threshold": settings.default_threshold,
            "end_token": vocab.end_token,
            "templates": list(vocab.templates),
        },
    )
    save_onnx(proto, path)


@dataclass(frozen=True)
class DeepLogParity:
    sessions: int
    windows: int
    max_abs_logit_diff: float
    scores_differing: int  # sessions whose score (worst rank) is not the same

    @property
    def passed(self) -> bool:
        return self.max_abs_logit_diff <= LOGIT_TOLERANCE and self.scores_differing == 0


def deeplog_parity(model_dir: Path, onnx_path: Path, sequences: list[list[int]]) -> DeepLogParity:
    """Compare PyTorch and ONNX Runtime on every window of these sessions."""
    from logad.deeplog import load, logits_of, score_sequences
    from logad.sequences import stack_windows

    model, vocab, settings = load(model_dir)
    runtime = DeepLogRuntime(onnx_path, threads=0)  # all cores: this is a batch job
    contexts, _, _ = stack_windows([vocab.encode(s) for s in sequences], settings.window, vocab.end)
    torch_logits = logits_of(model, contexts)
    onnx_logits = np.concatenate(
        [runtime.logits(contexts[i : i + 8192]) for i in range(0, len(contexts), 8192)]
    )
    torch_scores = score_sequences(model, vocab, sequences, settings.window)
    onnx_scores = runtime.score(sequences)
    return DeepLogParity(
        sessions=len(sequences),
        windows=len(contexts),
        max_abs_logit_diff=float(np.abs(torch_logits - onnx_logits).max(initial=0.0)),
        scores_differing=int(np.sum(torch_scores != onnx_scores)),
    )


# ---------------------------------------------------------------- LogBERT-lite


def export_logbert(model_dir: Path, path: Path) -> None:
    """``logbert.pt`` + ``logbert.json`` -> ``logbert.onnx``.

    Any number of sessions per call, each up to ``max_len`` tokens long.
    """
    import torch

    from logad.logbert import NAME, TITLE, load

    model, vocab, settings, top_g = load(model_dir)
    example = torch.full((3, 7), 2, dtype=torch.int64)  # different sizes: neither is fixed
    with _quiet_exporter():
        program = torch.onnx.export(
            model,
            (example,),
            dynamo=True,
            verbose=False,
            input_names=["tokens"],
            output_names=["logits"],
            dynamic_shapes={
                "tokens": {
                    0: torch.export.Dim("sessions"),
                    1: torch.export.Dim("length", max=settings.max_len),
                }
            },
        )
    if program is None:  # only for the old exporter, which writes to a file itself
        raise RuntimeError("torch.onnx.export returned no program")
    proto = program.model_proto
    _strip_node_metadata(proto)
    _set_metadata(
        proto,
        {
            "model": NAME,
            "title": TITLE,
            "top_g": top_g,
            "max_len": settings.max_len,
            "mask_token": model.mask_token,
            "default_threshold": 0.5,
            "end_token": vocab.end_token,
            "templates": list(vocab.templates),
        },
    )
    save_onnx(proto, path)


@dataclass(frozen=True)
class LogBERTParity:
    sessions: int
    hidden_positions: int  # model inputs compared: one per position of each session
    max_abs_logit_diff: float
    scores_differing: int  # sessions whose score (misses) is not the same

    @property
    def passed(self) -> bool:
        return self.max_abs_logit_diff <= LOGIT_TOLERANCE and self.scores_differing == 0

    def report(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "distinct_sessions": self.sessions,
            "hidden_positions": self.hidden_positions,
            "max_abs_logit_diff": _significant(self.max_abs_logit_diff),
            "tolerance_abs": LOGIT_TOLERANCE,
            "scores_differing": self.scores_differing,
        }


def logbert_parity(model_dir: Path, onnx_path: Path, sequences: list[list[int]]) -> LogBERTParity:
    """Compare PyTorch (CPU) and ONNX Runtime on every masked input of these sessions."""
    from logad.logbert import load, logits_of
    from logad.sequences import count_misses, masked_ranks

    model, vocab, settings, top_g = load(model_dir)
    runtime = LogBERTRuntime(onnx_path, threads=0)  # all cores: this is a batch job
    worst = 0.0

    def both(tokens: Tokens) -> npt.NDArray[np.float32]:
        nonlocal worst
        torch_logits = logits_of(model, tokens)
        worst = max(worst, float(np.abs(torch_logits - runtime.logits(tokens)).max(initial=0.0)))
        return torch_logits

    ranks_, owners = masked_ranks(both, vocab, sequences, model.mask_token, settings.max_len)
    torch_scores = count_misses(ranks_, owners, len(sequences), top_g)
    onnx_scores = runtime.score(sequences)
    return LogBERTParity(
        sessions=len(sequences),
        hidden_positions=len(ranks_),
        max_abs_logit_diff=worst,
        scores_differing=int(np.sum(torch_scores != onnx_scores)),
    )


# ---------------------------------------------------------------- PCA residual


def pca_graph(
    model: PCAResidual,
    features: list[str],
    metadata: Mapping[str, Any] | None = None,
    surcharges: Sequence[Surcharge] = (),
) -> onnx.ModelProto:
    """The PCA residual score as an ONNX graph: counts (float64) -> squared residual.

    ``metadata`` adds to what the file says about itself (the shop's models add their
    service and alert threshold).

    ``surcharges`` are added to the score, in the graph: the shop's models have one for a
    minute without a line and one for a line never seen in training (ADR 0095)."""
    weights, mean, axes = model.residual_parts()
    n = len(features)
    if mean.shape != (n,):
        raise ValueError(f"the model has {mean.shape[0]} features, the names list {n}")
    initializers = [
        numpy_helper.from_array(mean, "mean"),
        numpy_helper.from_array(np.ascontiguousarray(axes.T), "axes_t"),
        numpy_helper.from_array(np.ascontiguousarray(axes), "axes"),
        numpy_helper.from_array(np.array([1], dtype=np.int64), "row_axis"),
    ]
    nodes = []
    weighted = "counts"
    if weights is not None:
        initializers.append(numpy_helper.from_array(weights, "idf"))
        nodes.append(helper.make_node("Mul", ["counts", "idf"], ["weighted"]))
        weighted = "weighted"
    nodes += [
        helper.make_node("Sub", [weighted, "mean"], ["centred"]),
        helper.make_node("MatMul", ["centred", "axes_t"], ["projected"]),
        helper.make_node("MatMul", ["projected", "axes"], ["explained"]),
        helper.make_node("Sub", ["centred", "explained"], ["residual"]),
        helper.make_node("Mul", ["residual", "residual"], ["squared"]),
        helper.make_node(
            "ReduceSum",
            ["squared", "row_axis"],
            ["residual_score" if surcharges else "score"],
            keepdims=0,
        ),
    ]
    if surcharges:
        initializers.append(numpy_helper.from_array(np.array(0.0, dtype=np.float64), "zero"))
    for i, rule in enumerate(surcharges):
        column = np.array(features.index(rule.feature), dtype=np.int64)
        initializers += [
            numpy_helper.from_array(column, f"column_{i}"),
            numpy_helper.from_array(np.array(rule.amount, dtype=np.float64), f"amount_{i}"),
        ]
        compare = "Equal" if rule.when == "zero" else "Greater"
        before = "residual_score" if i == 0 else f"score_{i}"
        after = "score" if i == len(surcharges) - 1 else f"score_{i + 1}"
        nodes += [
            helper.make_node("Gather", ["counts", f"column_{i}"], [f"value_{i}"], axis=1),
            helper.make_node(compare, [f"value_{i}", "zero"], [f"applies_{i}"]),
            helper.make_node("Where", [f"applies_{i}", f"amount_{i}", "zero"], [f"added_{i}"]),
            helper.make_node("Add", [before, f"added_{i}"], [after]),
        ]
    graph = helper.make_graph(
        nodes,
        "pca_residual",
        [helper.make_tensor_value_info("counts", TensorProto.DOUBLE, ["sessions", n])],
        [helper.make_tensor_value_info("score", TensorProto.DOUBLE, ["sessions"])],
        initializers,
    )
    proto = helper.make_model(
        graph,
        opset_imports=[helper.make_opsetid("", OPSET)],
        producer_name="logad",
        ir_version=IR_VERSION,
    )
    _set_metadata(
        proto,
        {
            "model": model.name,
            "title": model.title,
            "weighting": model.weighting,
            "components": int(axes.shape[0]),
            "default_threshold": model.default_threshold,
            "features": features,
            **(metadata or {}),
        },
    )
    return proto


def export_pca(model_path: Path, features: list[str], path: Path) -> None:
    """``pca.joblib`` -> ``pca.onnx``. joblib is pickle: load only files this pipeline wrote."""
    model = joblib.load(model_path)
    if not isinstance(model, PCAResidual):
        raise TypeError(f"{model_path}: expected a PCAResidual, got {type(model).__name__}")
    save_onnx(pca_graph(model, features), path)


@dataclass(frozen=True)
class PCAParity:
    sessions: int
    max_abs_score_diff: float
    max_rel_score_diff: float
    counts_match: bool  # the runtime's own counting gives features.parquet's rows
    alerts_differing: int  # sessions flagged by one version only, at the default threshold

    @property
    def passed(self) -> bool:
        return (
            self.max_rel_score_diff <= PCA_TOLERANCE
            and self.counts_match
            and self.alerts_differing == 0
        )


def pca_parity(
    model_path: Path, onnx_path: Path, counts: Floats, sequences: list[list[int]]
) -> PCAParity:
    """Compare the scikit-learn model and ONNX Runtime on the same sessions."""
    model: PCAResidual = joblib.load(model_path)
    runtime = PCARuntime(onnx_path, threads=0)
    expected = model.score(counts)
    got = runtime.score_counts(counts)
    diff = np.abs(expected - got)
    threshold = float(model.default_threshold or 0.0)
    return PCAParity(
        sessions=len(counts),
        max_abs_score_diff=float(diff.max(initial=0.0)),
        max_rel_score_diff=float((diff / np.maximum(np.abs(expected), 1.0)).max(initial=0.0)),
        counts_match=bool(np.array_equal(runtime.counts(sequences), counts)),
        alerts_differing=int(np.sum((expected >= threshold) != (got >= threshold))),
    )


# ---------------------------------------------------------------- the pipeline stage


def _significant(value: float) -> float:
    """Three significant digits: enough to read, stable enough to compare between runs."""
    return float(f"{value:.3g}")


def export_hdfs(
    pca_path: Path,
    deeplog_dir: Path,
    features_path: Path,
    sessions_path: Path,
    out_dir: Path,
    report_path: Path,
) -> dict[str, dict[str, Any]]:
    """Export PCA and DeepLog, check both on every val/test session, write the parity report.

    Raises ``ParityError`` (after writing the report) if either model disagrees.
    """
    features = pl.read_parquet(features_path).filter(pl.col("split").is_in(SCORED_SPLITS))
    sessions = pl.read_parquet(sessions_path).select("session_id", "template_ids")
    scored = features.select("session_id").join(
        sessions, on="session_id", how="left", maintain_order="left"
    )
    counts, _ = feature_matrix(features)
    names = [c for c in features.columns if c not in ("session_id", "split", "is_anomaly")]
    sequences: list[list[int]] = scored["template_ids"].to_list()
    distinct: list[list[int]] = scored["template_ids"].unique(maintain_order=True).to_list()

    pca_onnx, deeplog_onnx = out_dir / "pca.onnx", out_dir / "deeplog.onnx"
    export_pca(pca_path, names, pca_onnx)
    export_deeplog(deeplog_dir, deeplog_onnx)
    pca = pca_parity(pca_path, pca_onnx, counts, sequences)
    deep = deeplog_parity(deeplog_dir, deeplog_onnx, distinct)

    report = {
        "pca": {
            "passed": pca.passed,
            "sessions": pca.sessions,
            "max_abs_score_diff": _significant(pca.max_abs_score_diff),
            "max_rel_score_diff": _significant(pca.max_rel_score_diff),
            "tolerance_rel": PCA_TOLERANCE,
            "counts_match": pca.counts_match,
            "alerts_differing": pca.alerts_differing,
            "source_bytes": pca_path.stat().st_size,
            "onnx_bytes": pca_onnx.stat().st_size,
        },
        "deeplog": {
            "passed": deep.passed,
            "distinct_sessions": deep.sessions,
            "windows": deep.windows,
            "max_abs_logit_diff": _significant(deep.max_abs_logit_diff),
            "tolerance_abs": LOGIT_TOLERANCE,
            "scores_differing": deep.scores_differing,
            "source_bytes": (deeplog_dir / "deeplog.pt").stat().st_size,
            "onnx_bytes": deeplog_onnx.stat().st_size,
        },
    }
    write_json(report_path, report)
    for name, result in report.items():
        log.info("%s parity: %s", name, result)
    failed = [name for name, result in report.items() if not result["passed"]]
    if failed:
        raise ParityError(f"ONNX output differs from the original for {failed}; see {report_path}")
    return report
