"""Did a change make the models worse? (task 9.3, ADR 0083)

Both commands train and evaluate as the pipeline does (``dvc.yaml``), with the settings of
``params.yaml``, then compare the results with recorded ones:

- ``logad gate``: on a small real sample (``tests/fixtures/quality``), in half a minute. CI
  runs it when a pull request can affect the models. It covers the HDFS models and the
  shop's window models, which the platform runs.
- ``logad benchmark``: on the full HDFS_v1, against the published results. CI runs it weekly.

A tolerance leaves room for what is chance: DeepLog's F1 on the sample moves between 0.82 and
0.87 with nothing but its random seed.
"""

from __future__ import annotations

import json
import logging
import lzma
import shutil
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from log_templates import DrainSettings, TemplateParser
from logad.evaluate import evaluate_hdfs
from logad.features import featurize_hdfs
from logad.files import write_json
from logad.hdfs import parse_log
from logad.sessionize import SplitFractions, sessionize_hdfs
from logad.shop_windows import WindowSettings, train_shop_windows
from logad.train import train_hdfs

log = logging.getLogger(__name__)

SAMPLE_TOLERANCE = 0.05  # F1, on the sample's 29 or so anomalies of the test split
FULL_TOLERANCE = 0.02  # F1, on the full test split
#: Published with the others, and trained on Kaggle's GPU (ADR 0012): not re-run here.
TRAINED_ELSEWHERE = ("logbert",)
DEPLOYED = "pca"  # the shop's window model that the platform runs (ADR 0033)

Results = Mapping[str, Any]
Rule = Literal["at least", "at most", "exactly"]


# ---------------------------------------------------------------- comparing
@dataclass(frozen=True)
class Check:
    """One recorded number and what it is now."""

    what: str
    recorded: float
    now: float | None  # None: this run did not measure it
    limit: float
    rule: Rule = "at least"

    @property
    def passed(self) -> bool:
        if self.now is None:
            return False
        if self.rule == "exactly":
            return self.now == self.limit
        room = self.now - self.limit if self.rule == "at least" else self.limit - self.now
        return room >= -1e-9

    @property
    def verdict(self) -> str:
        if self.now is None:
            return "NOT MEASURED"
        return "ok" if self.passed else "CHANGED" if self.rule == "exactly" else "WORSE"


def f1_checks(recorded: Results, now: Results, tolerance: float) -> list[Check]:
    """Every recorded model's F1 on the test split. A model that is gone does not pass."""
    return [
        Check(
            f"F1, {model}",
            results["f1"],
            now[model]["f1"] if model in now else None,
            round(results["f1"] - tolerance, 4),
        )
        for model, results in recorded.items()
    ]


def gate_checks(recorded: Results, now: Results) -> list[Check]:
    """The sample's results. How many templates the parser finds is exact: merging two of
    them hid a failure once (docs/results/hdfs-parsing.md), and the F1 hardly shows it."""
    hdfs, shop = recorded["hdfs"], recorded["shop"]
    caught, alarms = "faults_caught", "alarms_outside_faults"
    return [
        Check(
            "templates in the HDFS sample",
            hdfs["templates"],
            now["hdfs"]["templates"],
            hdfs["templates"],
            "exactly",
        ),
        *f1_checks(hdfs["models"], now["hdfs"]["models"], SAMPLE_TOLERANCE),
        Check(
            f"shop: faults caught, of {shop['faults']}",
            shop[caught],
            now["shop"][caught],
            shop[caught],
        ),
        Check(
            "shop: alarms outside faults",
            shop[alarms],
            now["shop"][alarms],
            shop[alarms],
            "at most",
        ),
    ]


def table(title: str, checks: Sequence[Check], notes: Sequence[str] = ()) -> str:
    """Markdown, for the terminal and for the run's summary page."""

    def number(value: float | None) -> str:
        if value is None:
            return "-"
        return f"{value}" if isinstance(value, int) else f"{value:.3f}"

    lines = [
        f"### {title}",
        "",
        "| | Recorded | Now | Allowed | |",
        "| --- | ---: | ---: | --- | --- |",
        *(
            f"| {c.what} | {number(c.recorded)} | {number(c.now)}"
            f" | {c.rule} {number(c.limit)} | {c.verdict} |"
            for c in checks
        ),
        "",
        *notes,
    ]
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- training
def run_hdfs(log_path: Path, labels_path: Path, work: Path, params: Results) -> dict[str, Any]:
    """The HDFS pipeline, from raw lines to each model's results on the test split. LogBERT is
    left out: it is trained on Kaggle. What the stages write stays in `work`."""
    from logad.deeplog import train_deep_hdfs  # PyTorch: install with ml[train]

    models, reports = work / "models", work / "reports"
    deep = work / "models_deeplog"
    scores = [work / "scores.parquet", work / "scores_deeplog.parquet"]
    parser = TemplateParser(DrainSettings(**params.get("parse", {})))
    stats = parse_log(log_path, work, parser)
    sessionize_hdfs(
        work / "events.parquet", labels_path, work, SplitFractions(**params.get("split", {}))
    )
    featurize_hdfs(work / "sessions.parquet", work)
    train_hdfs(work / "features.parquet", models, scores[0], params.get("models"))
    train_deep_hdfs(work / "sessions.parquet", deep, scores[1], params.get("deeplog"))
    evaluate_hdfs(
        scores,
        [models / "train_summary.json", deep / "train_summary.json"],
        reports,
        reports / "benchmark.md",
        reports / "pr-curves.png",
    )
    metrics = json.loads((reports / "metrics.json").read_text(encoding="utf-8"))
    return {
        "templates": stats.templates,
        "models": {model: splits["test"] for model, splits in metrics.items()},
    }


def run_shop(sample: Path, work: Path, params: Results) -> dict[str, int]:
    """The shop's window models, trained on its normal minutes; what the deployed one says
    about the labelled chaos checks."""
    report = train_shop_windows(
        sample / "baseline",
        work / "models",
        work / "metrics.json",
        WindowSettings.from_mapping(params.get("shop_windows")),
        dev_dir=sample / "chaos-checks",
    )
    result = report["dev"]["models"][DEPLOYED]
    return {
        "faults": result["faults"],
        "faults_caught": result["faults_caught"],
        "alarms_outside_faults": len(result["alarms_outside_faults"]),
    }


# ---------------------------------------------------------------- the commands
def gate(
    sample: Path, recorded_path: Path, work: Path, params: Results, *, record: bool = False
) -> tuple[bool, str]:
    """Trains on the sample. Returns whether nothing got worse, and the table; with `record`,
    writes the results as the recorded ones instead."""
    started = time.monotonic()
    work.mkdir(parents=True, exist_ok=True)
    with lzma.open(sample / "hdfs" / "HDFS.log.xz") as packed, (work / "HDFS.log").open("wb") as f:
        shutil.copyfileobj(packed, f)
    now = {
        "hdfs": run_hdfs(
            work / "HDFS.log", sample / "hdfs" / "anomaly_label.csv", work / "hdfs", params
        ),
        "shop": run_shop(sample / "shop", work / "shop", params),
    }
    if record:
        recorded_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(recorded_path, now)
    checks = gate_checks(json.loads(recorded_path.read_text(encoding="utf-8")), now)
    passed = all(check.passed for check in checks)
    notes = [f"Trained and evaluated in {time.monotonic() - started:.0f} s."]
    if not passed:
        notes.append(
            "If this is meant, record the new results (`task ml:gate -- --record`) and say why"
            " in the pull request."
        )
    return passed, table("Models on the sample", checks, notes)


def benchmark(raw: Path, published_path: Path, work: Path, params: Results) -> tuple[bool, str]:
    """Trains on the full HDFS_v1. Returns whether no model is worse than published."""
    started = time.monotonic()
    work.mkdir(parents=True, exist_ok=True)
    now = run_hdfs(raw / "HDFS.log", raw / "preprocessed" / "anomaly_label.csv", work, params)
    published = json.loads(published_path.read_text(encoding="utf-8"))
    recorded = {
        model: splits["test"]
        for model, splits in published.items()
        if model not in TRAINED_ELSEWHERE
    }
    checks = f1_checks(recorded, now["models"], FULL_TOLERANCE)
    passed = all(check.passed for check in checks)
    notes = [
        f"{now['templates']} templates. Trained and evaluated in"
        f" {(time.monotonic() - started) / 60:.0f} min.",
        "LogBERT-lite is trained on Kaggle's GPU, so it is not run here.",
    ]
    return passed, table("HDFS_v1 benchmark, against the published results", checks, notes)
