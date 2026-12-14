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
from collections.abc import Mapping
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


def evaluate_hdfs(
    scores_path: Path,
    summary_path: Path,
    out_dir: Path,
    benchmark_path: Path,
    figure_path: Path,
) -> list[ModelReport]:
    """scores.parquet + train_summary.json -> metrics, PR-curve figures, benchmark page.

    Writes ``out_dir/evaluation.json`` (everything) and ``out_dir/metrics.json``
    (the headline numbers, compared by ``dvc metrics diff``).
    """
    scores = pl.read_parquet(scores_path)
    models: list[dict[str, Any]] = json.loads(summary_path.read_text())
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
                PRCurve(report.title, recall, precision, (point.recall, point.precision))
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


def render_benchmark(
    reports: list[ModelReport],
    sizes: Mapping[str, SplitSize],
    light_figure: str,
    dark_figure: str,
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
        "[hdfs-baselines.md](hdfs-baselines.md).",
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
