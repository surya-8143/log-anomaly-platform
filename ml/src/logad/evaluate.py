"""Turn scores into alerts and measure them: thresholds from validation, the test split once.

Protocol (ADR 0005):

1. For each model, choose the threshold with the best F1 on the **validation** split.
2. Freeze it and apply it to the **test** split, which no choice has looked at.
3. Report precision, recall, F1 (with a bootstrap 95 % interval), the confusion
   matrix and average precision, next to what each model's own threshold rule gives.

A session is flagged as anomalous when ``score >= threshold``.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import polars as pl
from sklearn.metrics import average_precision_score, precision_recall_curve

from logad.files import write_json
from logad.plots import PRCurve, PRPanel, plot_pr_curves

log = logging.getLogger(__name__)

Scores = npt.NDArray[np.float64]
Labels = npt.NDArray[np.bool_]

BOOTSTRAP_ROUNDS = 1_000

#: Each model's colour slot in the figures. A model keeps its colour when others are
#: added; a model not listed here takes the lowest free slot.
SERIES_SLOTS = {"pca": 0, "iforest": 1, "logreg_reference": 2, "deeplog": 3, "logbert": 4}


@dataclass(frozen=True)
class OperatingPoint:
    """What one threshold does on one split."""

    threshold: float
    precision: float  # share of alerts that are real anomalies
    recall: float  # share of anomalies that raise an alert
    f1: float  # harmonic mean of precision and recall
    false_alert_rate: float  # share of normal sessions flagged
    tp: int  # anomalies flagged
    fp: int  # normal sessions flagged: false alerts
    fn: int  # anomalies missed
    tn: int  # normal sessions left alone

    @classmethod
    def at(cls, y: Labels, scores: Scores, threshold: float) -> OperatingPoint:
        flagged = scores >= threshold
        tp = int(np.sum(flagged & y))
        fp = int(np.sum(flagged & ~y))
        fn = int(np.sum(~flagged & y))
        tn = int(np.sum(~flagged & ~y))
        return cls(
            threshold=float(threshold),
            precision=_ratio(tp, tp + fp),
            recall=_ratio(tp, tp + fn),
            f1=_ratio(2 * tp, 2 * tp + fp + fn),
            false_alert_rate=_ratio(fp, fp + tn),
            tp=tp,
            fp=fp,
            fn=fn,
            tn=tn,
        )


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def best_f1_threshold(y: Labels, scores: Scores) -> float:
    """The threshold with the highest F1 on these sessions.

    It is placed halfway between the lowest flagged score and the next lower one:
    the decisions here are the same, but the threshold does not sit exactly on a
    score that was seen, so a slightly lower anomaly elsewhere is still caught.
    """
    if not y.any():
        raise ValueError("cannot choose a threshold: no anomalies in these sessions")
    precision, recall, thresholds = precision_recall_curve(y, scores)
    p, r = precision[:-1], recall[:-1]  # the last point (recall 0) has no threshold
    f1 = np.divide(2 * p * r, p + r, out=np.zeros_like(p), where=(p + r) > 0)
    chosen = float(thresholds[int(np.argmax(f1))])
    below = scores[scores < chosen]
    return (chosen + float(below.max())) / 2 if below.size else chosen


def bootstrap_f1(
    point: OperatingPoint, rounds: int = BOOTSTRAP_ROUNDS, seed: int = 0
) -> tuple[float, float]:
    """95 % percentile interval of F1 when the sessions are resampled with replacement.

    F1 depends only on how many sessions fall in each cell of the confusion matrix,
    so resampling n sessions is exactly one multinomial draw over the four cells.
    A draw with no anomalies and no alerts has no F1 (0 / 0) and is left out; that
    only happens with a handful of sessions.
    """
    cells = np.array([point.tp, point.fp, point.fn, point.tn], dtype=np.float64)
    n = int(cells.sum())
    draws = np.random.default_rng(seed).multinomial(n, cells / n, size=rounds)
    tp, fp, fn = draws[:, 0], draws[:, 1], draws[:, 2]
    denominator = 2 * tp + fp + fn
    defined = denominator > 0
    if not defined.any():
        raise ValueError("F1 is undefined: no anomalies and no alerts")
    f1 = 2 * tp[defined] / denominator[defined]
    low, high = np.percentile(f1, [2.5, 97.5])
    return float(low), float(high)


@dataclass(frozen=True)
class ModelReport:
    model: str
    title: str
    supervised: bool
    val_average_precision: float
    test_average_precision: float
    val: OperatingPoint  # at the threshold chosen on validation
    test: OperatingPoint  # the same threshold on the test split
    test_f1_ci95: tuple[float, float]
    default_rule: str | None
    default_val: OperatingPoint | None  # at the model's own threshold rule
    default_test: OperatingPoint | None


def evaluate_model(
    model: Mapping[str, Any],
    y_val: Labels,
    val_scores: Scores,
    y_test: Labels,
    test_scores: Scores,
) -> ModelReport:
    """``model`` is one entry of train_summary.json (name, title, default threshold...)."""
    threshold = best_f1_threshold(y_val, val_scores)  # validation only
    test = OperatingPoint.at(y_test, test_scores, threshold)
    default = model.get("default_threshold")
    return ModelReport(
        model=model["model"],
        title=model.get("title", model["model"]),
        supervised=bool(model.get("supervised", False)),
        val_average_precision=float(average_precision_score(y_val, val_scores)),
        test_average_precision=float(average_precision_score(y_test, test_scores)),
        val=OperatingPoint.at(y_val, val_scores, threshold),
        test=test,
        test_f1_ci95=bootstrap_f1(test),
        default_rule=model.get("default_rule"),
        default_val=None if default is None else OperatingPoint.at(y_val, val_scores, default),
        default_test=None if default is None else OperatingPoint.at(y_test, test_scores, default),
    )


@dataclass(frozen=True)
class SplitSize:
    sessions: int
    anomalies: int

    @property
    def anomaly_rate(self) -> float:
        return _ratio(self.anomalies, self.sessions)


def series_slots(models: Sequence[str]) -> dict[str, int]:
    """Colour slot per model: its slot in ``SERIES_SLOTS``, else the lowest free one."""
    slots = {m: SERIES_SLOTS[m] for m in models if m in SERIES_SLOTS}
    free = (i for i in range(len(SERIES_SLOTS) + len(models)) if i not in slots.values())
    return {m: slots[m] if m in slots else next(free) for m in models}


def load_scores(paths: Sequence[Path]) -> pl.DataFrame:
    """The score files of every training stage, joined on the session.

    Each file must hold the same sessions with the same split and label, and no two
    files may score the same model.
    """
    keys = ["session_id", "split", "is_anomaly"]
    merged = pl.read_parquet(paths[0])
    for path in paths[1:]:
        frame = pl.read_parquet(path)
        shared = (set(frame.columns) & set(merged.columns)) - set(keys)
        if shared:
            raise ValueError(f"{path}: scores {sorted(shared)} are already in another file")
        if not frame.select(keys).sort("session_id").equals(merged.select(keys).sort("session_id")):
            raise ValueError(f"{path}: different sessions, splits or labels than {paths[0]}")
        merged = merged.join(
            frame.drop("split", "is_anomaly"), on="session_id", how="left", maintain_order="left"
        )
    return merged


def load_summaries(paths: Sequence[Path]) -> list[dict[str, Any]]:
    """Every stage's train summary in one list: unsupervised models first, in file order.

    The supervised reference goes last, so it never sits among the models it is
    compared with. Model names must be unique.
    """
    models: list[dict[str, Any]] = [
        m for path in paths for m in json.loads(path.read_text(encoding="utf-8"))
    ]
    names = [m["model"] for m in models]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise ValueError(f"models trained by more than one stage: {duplicates}")
    return sorted(models, key=lambda m: bool(m.get("supervised", False)))


@dataclass(frozen=True)
class Cost:
    """What a model costs to train, store and run (task 2.6). None: not measured."""

    model: str
    trained_on: str  # "CPU", or "GPU (<name>)" for a model imported from Kaggle
    fit_seconds: float | None
    served_with: str | None  # the runtime of the latency below
    size_bytes: int | None  # the file that would be served: the ONNX file if exported
    session_p50_ms: float | None  # one session, one CPU thread
    session_p95_ms: float | None


def trained_on(model: str, model_dirs: Sequence[Path]) -> str:
    """ "CPU" for the local stages; an import (ADR 0013) records where it was trained."""
    for folder in model_dirs:
        path = folder / "import.json"
        if path.is_file():
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("model") == model:
                gpu = record.get("environment", {}).get("gpu", "none")
                return "CPU" if gpu == "none" else f"GPU ({gpu})"
    return "CPU"


def model_costs(
    models: Sequence[Mapping[str, Any]],
    latency: Mapping[str, Any] | None,
    model_dirs: Sequence[Path] = (),
) -> list[Cost]:
    """Training time from the train summaries; size and latency from ``latency.json``.

    The latency is the one-session case, from ONNX Runtime when the model is
    exported; the size is that of the ONNX file when there is one.
    """
    timings = (latency or {}).get("timings", [])
    sizes: Mapping[str, int] = (latency or {}).get("sizes_bytes", {})
    costs = []
    for m in models:
        name = m["model"]
        sessions = [
            t for t in timings if t["model"] == name and t["case"].startswith("one session")
        ]
        sessions.sort(key=lambda t: t["runtime"] != "ONNX Runtime")  # ONNX first
        timing = sessions[0] if sessions else None
        size = next(
            (sizes[f] for f in (f"{name}.onnx", f"{name}.joblib", f"{name}.pt") if f in sizes),
            None,
        )
        fit = m.get("fit_seconds")
        costs.append(
            Cost(
                model=name,
                trained_on=trained_on(name, model_dirs),
                fit_seconds=None if fit is None else float(fit),
                served_with=None if timing is None else timing["runtime"],
                size_bytes=size,
                session_p50_ms=None if timing is None else float(timing["p50_ms"]),
                session_p95_ms=None if timing is None else float(timing["p95_ms"]),
            )
        )
    return costs


def load_latency(path: Path | None) -> dict[str, Any] | None:
    """``latency.json`` from ``task ml:bench``, or None when there is none."""
    if path is None or not path.is_file():
        return None
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def evaluate_hdfs(
    scores_paths: Sequence[Path],
    summary_paths: Sequence[Path],
    out_dir: Path,
    benchmark_path: Path,
    figure_path: Path,
    latency_path: Path | None = None,
    model_dirs: Sequence[Path] = (),
) -> list[ModelReport]:
    """Scores + train summaries of every stage -> metrics, PR-curve figures, benchmark page.

    Writes ``out_dir/evaluation.json`` (everything) and ``out_dir/metrics.json``
    (the headline numbers, compared by ``dvc metrics diff``). With ``latency_path``
    (``task ml:bench``), the page also shows what each model costs.
    """
    scores = load_scores(scores_paths)
    models = load_summaries(summary_paths)
    latency = load_latency(latency_path)
    costs = model_costs(models, latency, model_dirs) if latency is not None else []
    slots = series_slots([m["model"] for m in models])
    val = scores.filter(pl.col("split") == "val")
    test = scores.filter(pl.col("split") == "test")
    y_val = val["is_anomaly"].to_numpy()
    y_test = test["is_anomaly"].to_numpy()
    sizes = {
        "val": SplitSize(val.height, int(y_val.sum())),
        "test": SplitSize(test.height, int(y_test.sum())),
    }

    reports = []
    panels = [
        PRPanel("Validation: thresholds chosen here", sizes["val"].anomaly_rate, []),
        PRPanel("Test: used once, with those thresholds", sizes["test"].anomaly_rate, []),
    ]
    for model in models:
        column = f"score_{model['model']}"
        val_scores = val[column].to_numpy().astype(np.float64)
        test_scores = test[column].to_numpy().astype(np.float64)
        report = evaluate_model(model, y_val, val_scores, y_test, test_scores)
        reports.append(report)
        for panel, y, s, point in (
            (panels[0], y_val, val_scores, report.val),
            (panels[1], y_test, test_scores, report.test),
        ):
            precision, recall, _ = precision_recall_curve(y, s)
            panel.curves.append(
                PRCurve(
                    report.title,
                    recall,
                    precision,
                    (point.recall, point.precision),
                    slots[report.model],
                )
            )
        log.info(
            "%s: threshold %.4g, test F1 %.3f (val F1 %.3f)",
            report.model,
            report.test.threshold,
            report.test.f1,
            report.val.f1,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    evaluation: dict[str, Any] = {
        "splits": {k: asdict(v) for k, v in sizes.items()},
        "models": [asdict(r) for r in reports],
        "costs": [asdict(c) for c in costs],
    }
    write_json(out_dir / "evaluation.json", evaluation)
    write_json(out_dir / "metrics.json", headline_metrics(reports))

    dark_path = figure_path.with_name(f"{figure_path.stem}-dark{figure_path.suffix}")
    plot_pr_curves(panels, figure_path, "light")
    plot_pr_curves(panels, dark_path, "dark")

    benchmark_path.parent.mkdir(parents=True, exist_ok=True)
    benchmark_path.write_text(
        render_benchmark(
            reports,
            sizes,
            light_figure=_relative(figure_path, benchmark_path.parent),
            dark_figure=_relative(dark_path, benchmark_path.parent),
            costs=costs,
        ),
        encoding="utf-8",
        newline="\n",
    )
    return reports


def headline_metrics(reports: list[ModelReport]) -> dict[str, dict[str, dict[str, float]]]:
    """The few numbers worth comparing between runs, per model and split.

    This is the DVC metrics file (`dvc metrics diff`). Rounded to 4 decimals, so
    tiny floating-point differences between machines do not show up as changes.
    """

    def split(point: OperatingPoint, average_precision: float) -> dict[str, float]:
        return {
            "average_precision": round(average_precision, 4),
            "precision": round(point.precision, 4),
            "recall": round(point.recall, 4),
            "f1": round(point.f1, 4),
        }

    return {
        r.model: {
            "val": split(r.val, r.val_average_precision),
            "test": split(r.test, r.test_average_precision),
        }
        for r in reports
    }


def _relative(path: Path, start: Path) -> str:
    return Path(os.path.relpath(path, start)).as_posix()


def _pct(value: float) -> str:
    return f"{100 * value:.2f} %"


def _bytes(size: int | None) -> str:
    """Decimal units: 5,070 -> "5.07 kB"; 3,587,229 -> "3.59 MB"."""
    if size is None:
        return "not measured"
    for unit, scale in (("MB", 1e6), ("kB", 1e3)):
        if size >= scale:
            return f"{size / scale:.3g} {unit}"
    return f"{size} B"


def _cost_row(title: str, c: Cost) -> str:
    fit = "not recorded" if c.fit_seconds is None else f"{c.fit_seconds:.3g} s"
    if c.session_p50_ms is None or c.session_p95_ms is None:
        speed = "not measured"
    else:
        speed = f"{c.session_p50_ms:.3g} / {c.session_p95_ms:.3g}"
    return (
        f"| {title} | {c.trained_on} | {fit} | {c.served_with or 'not measured'} "
        f"| {_bytes(c.size_bytes)} | {speed} |"
    )


def render_benchmark(
    reports: list[ModelReport],
    sizes: Mapping[str, SplitSize],
    light_figure: str,
    dark_figure: str,
    costs: Sequence[Cost] = (),
) -> str:
    """The benchmark page (Markdown). Generated: edit this function, not the page."""
    rounds = f"{BOOTSTRAP_ROUNDS:,}"
    lines = [
        "# HDFS_v1 benchmark",
        "",
        "<!-- Generated by `logad evaluate` (`task ml:repro`). Do not edit by hand. -->",
        "",
        "Each model's alert threshold was chosen on the validation split (best F1), then "
        "applied once to the test split. No choice was made by looking at the test split. "
        "Protocol: [ADR 0005](../adr/0005-evaluation-protocol.md). Models and training: "
        "[hdfs-baselines.md](hdfs-baselines.md), [hdfs-deeplog.md](hdfs-deeplog.md) and "
        "[hdfs-logbert.md](hdfs-logbert.md).",
        "",
        "| Split | Sessions | Anomalies | Share |",
        "| --- | ---: | ---: | ---: |",
    ]
    for name, label in (("val", "validation"), ("test", "test")):
        s = sizes[name]
        lines.append(f"| {label} | {s.sessions:,} | {s.anomalies:,} | {_pct(s.anomaly_rate)} |")

    lines += [
        "",
        "## Test results",
        "",
        f"At the threshold chosen on validation. The F1 interval is a 95 % bootstrap over "
        f"the test sessions ({rounds} resamples). AP (average precision) needs no threshold.",
        "",
        "| Model | Precision | Recall | F1 | F1 95 % interval | AP |",
        "| --- | ---: | ---: | ---: | :---: | ---: |",
    ]
    for r in reports:
        low, high = r.test_f1_ci95
        lines.append(
            f"| {r.title} | {r.test.precision:.3f} | {r.test.recall:.3f} | **{r.test.f1:.3f}** "
            f"| [{low:.3f}, {high:.3f}] | {r.test_average_precision:.4f} |"
        )
    if any(r.supervised for r in reports):
        lines += [
            "",
            "The logistic regression is trained with the labels. It shows what labels "
            "would buy and is never deployed: the live system has no labels.",
        ]

    lines += [
        "",
        "## Confusion matrices (test)",
        "",
        "| Model | Anomalies caught | Anomalies missed | False alerts | Normal, not flagged "
        "| False-alert rate |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in reports:
        t = r.test
        lines.append(
            f"| {r.title} | {t.tp:,} | {t.fn:,} | {t.fp:,} | {t.tn:,} "
            f"| {100 * t.false_alert_rate:.3f} % |"
        )

    lines += [
        "",
        "## Validation and test side by side",
        "",
        "| Model | Threshold | Val precision | Val recall | Val F1 | Test F1 | Val AP | Test AP |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in reports:
        lines.append(
            f"| {r.title} | {r.val.threshold:.4g} | {r.val.precision:.3f} | {r.val.recall:.3f} "
            f"| {r.val.f1:.3f} | {r.test.f1:.3f} | {r.val_average_precision:.4f} "
            f"| {r.test_average_precision:.4f} |"
        )

    with_rule = [(r, r.default_test) for r in reports if r.default_test is not None]
    if with_rule:
        lines += [
            "",
            "## Each model's own threshold rule",
            "",
            "What the method's textbook threshold gives, without any tuning on labels.",
            "",
            "| Model | Rule | Threshold | Test precision | Test recall | Test F1 |",
            "| --- | --- | ---: | ---: | ---: | ---: |",
        ]
        for r, d in with_rule:
            lines.append(
                f"| {r.title} | {r.default_rule or 'none'} | {d.threshold:.4g} "
                f"| {d.precision:.3f} | {d.recall:.3f} | {d.f1:.3f} |"
            )

    if costs:
        titles = {r.model: r.title for r in reports}
        lines += [
            "",
            "## Cost: training time, size and speed",
            "",
            "Training time is the fit alone, on the hardware shown. The file is what a "
            "service would load: the ONNX file where the model is exported (ADR 0010). "
            "Latency is one median validation session scored on one CPU thread, in "
            "milliseconds (p50 / p95), measured by `task ml:bench`; details in "
            "[hdfs-onnx.md](hdfs-onnx.md) and `ml/reports/hdfs_v1/latency.json`.",
            "",
            "| Model | Trained on | Training time | Runtime | File size | One session, ms |",
            "| --- | --- | ---: | --- | ---: | ---: |",
        ]
        lines += [_cost_row(titles.get(c.model, c.model), c) for c in costs]

    lines += [
        "",
        "## Precision-recall curves",
        "",
        "<picture>",
        f'  <source media="(prefers-color-scheme: dark)" srcset="{dark_figure}">',
        f'  <img alt="Precision-recall curves of each model on the validation and test splits"'
        f' src="{light_figure}">',
        "</picture>",
        "",
        "Each line sweeps every possible threshold. The dot marks the threshold chosen on "
        "validation. The dashed line is what random scores would give: the share of anomalies.",
        "",
    ]
    return "\n".join(lines)
