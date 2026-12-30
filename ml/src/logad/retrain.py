"""Trains the shop's two live models again, and lets each new one try to beat the one that
runs (task 12.3, ADR 0105).

:func:`retrain` does, for the minutes the detector kept (``logad.training_data``, ADR 0104):

1. **Split** (:func:`split`). The newest ``test_share`` of the minutes are the exam's
   ordinary traffic. The last faults of chaos, with the quiet minutes before each, are its
   other part. Neither is trained on. The rest trains, if it is normal.
2. **Train** a challenger for each model, as ``task ml:train-shop`` does: the window model
   (``shop_windows``, ADR 0033) and the trace model (``shop_traces``, ADR 0034). The models
   that are only there for comparison are left out, so this needs no PyTorch.
3. **Examine** challenger and champion on the same minutes, both from the files the detector
   loads, and **decide** (``logad.gate``). Each model is decided by itself.
4. **Register** every challenger in MLflow, with its exam and the decision as tags, and store
   the decision as a model event. One that passed gets the alias ``challenger``. The champion
   stays what it is: the challenger judges beside it first (``logad.promotion``).

Too little data is not a failure but an answer (:class:`NotEnoughDataError`): a model that
saw a few hours, or an exam with two faults, says nothing.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from logad import shop_traces, shop_windows
from logad.chaos_eval import DEFAULT_MARGIN_S
from logad.files import sha256, write_json
from logad.gate import Decision, Exam, Questions, Span, decide, examine
from logad.latency import time_calls
from logad.model_events import told
from logad.runs import By, Run, recorded
from logad.runtime import PCARuntime
from logad.shop import UnreachableError, where
from logad.shop_registry import (
    CHALLENGER,
    CHAMPION,
    aliases,
    register_folder,
    tag_version,
    version_tags,
)
from logad.shop_traces import FetchedTraces, Lookup, TraceSettings
from logad.shop_windows import FetchedWindows, WindowSettings
from logad.tracking import server_is_up
from logad.training_data import (
    Kept,
    NotEnoughDataError,
    TrainingSet,
    build_training,
    read_training,
)
from logad.unattended import alone

WINDOWS, TRACES = shop_windows.REGISTERED_MODEL, shop_traces.REGISTERED_MODEL
REPORT = "report.json"
VERDICTS_TIMED = 2_000


class NoChampionError(RuntimeError):
    """There is no model to compare with."""


@dataclass(frozen=True)
class RetrainSettings:
    """``retraining`` in ``params.yaml``."""

    test_share: float = 0.25  # the newest share of the minutes: only for the exam
    least_training_hours: float = 18.0  # of normal minutes
    least_ordinary_hours: float = 4.0  # of minutes without a fault in the exam
    least_faults: int = 6
    most_faults: int = 24  # the last ones; a campaign's worth
    quiet_before_s: int = 600  # how much before each fault belongs to the exam
    verdict_budget_ms: float = 1.0  # a service's minute, or a request
    # The trial beside the champion (ADR 0106): hours of minutes, and how long a verdict may
    # take there. The detector judges once a minute, on a machine that did other things since,
    # so a verdict takes some ten times as long as in the exam.
    shadow_hours: float = 24.0
    shadow_verdict_ms: float = 10.0

    def __post_init__(self) -> None:
        if not 0.0 < self.test_share < 1.0:
            raise ValueError("test_share must be between 0 and 1")
        if not 1 <= self.least_faults <= self.most_faults:
            raise ValueError("least_faults must be from 1 to most_faults")
        if min(self.least_training_hours, self.least_ordinary_hours, self.quiet_before_s) < 0:
            raise ValueError("the least hours and quiet_before_s must not be negative")
        if min(self.verdict_budget_ms, self.shadow_hours, self.shadow_verdict_ms) <= 0:
            raise ValueError("verdict_budget_ms and the trial's settings must be more than 0")

    @classmethod
    def from_mapping(cls, settings: Mapping[str, Any] | None) -> RetrainSettings:
        """From a dict (YAML). An unknown key raises, so a typo cannot pass silently."""
        values = dict(settings or {})
        unknown = sorted(set(values) - {f.name for f in fields(cls)})
        if unknown:
            raise ValueError(f"unknown retraining settings: {unknown}")
        return cls(**values)


# ---------------------------------------------------------------- which minutes do what


@dataclass(frozen=True)
class Split:
    windows: pl.DataFrame  # TRAINING_WINDOWS: to train on, if `normal`
    traces: pl.DataFrame  # TRAINING_TRACES: likewise
    exam_windows: pl.DataFrame
    exam_traces: pl.DataFrame
    questions: Questions


def whole_faults(faults: pl.DataFrame, starts: pl.Series, length: timedelta) -> list[Span]:
    """The faults that ran to their end while the detector was watching, the earliest first:
    every minute of them is one of `starts`."""
    watched = set(starts)
    whole = []
    for fault in faults.filter(pl.col("status") == "ended").sort("start", "id").to_dicts():
        first = pl.Series([fault["start"]]).dt.truncate(length)[0]
        minutes = int((fault["ended_at"] - first) / length) + 1
        if all(first + n * length in watched for n in range(minutes)):
            whole.append(Span(fault["id"], fault["start"], fault["end"]))
    return whole


def split(kept: Kept, training: TrainingSet, settings: RetrainSettings) -> Split:
    """Which minutes train, and which are the exam's."""
    length = timedelta(seconds=kept.period.window_s)
    minutes = training.minutes.sort("start")
    starts = minutes.get_column("start")
    spans = tuple(
        Span(fault["id"], fault["start"], fault["end"]) for fault in kept.faults.to_dicts()
    )
    asked = whole_faults(kept.faults, starts, length)[-settings.most_faults :]
    if len(asked) < settings.least_faults:
        raise NotEnoughDataError(
            f"{len(asked)} faults of chaos to try the models on, and {settings.least_faults} are"
            " needed: run a campaign (`task chaos:campaign`)"
        )
    before = timedelta(seconds=settings.quiet_before_s)
    near = [replace(span, start=span.start - before) for span in asked]
    around = {minute for minute in starts if any(span.meets(minute, length) for span in near)}
    cut = starts[min(int(starts.len() * (1 - settings.test_share)), starts.len() - 1)]
    edge = set(training.windows.filter(shop_windows.next_to_gap(training.windows))["start"])
    ordinary = {
        minute
        for minute, fault in minutes.select("start", "fault_id").iter_rows()
        if minute >= cut and fault is None and minute not in edge  # an edge was cut short
    }
    _enough("of ordinary traffic to count false alarms in", len(ordinary) * length,
            settings.least_ordinary_hours)  # fmt: skip

    learned = (pl.col("start") < cut) & ~pl.col("start").is_in(sorted(around))
    normal = minutes.filter(learned & pl.col("normal")).height
    _enough("of normal traffic to train on", normal * length, settings.least_training_hours)
    # Minutes of the exam that lie in the training's part stay in the tables, as minutes that
    # are not normal: without them there would be a gap, and their neighbours would be left out.
    windows, traces = (
        table.filter(pl.col("start") < cut).with_columns(normal=pl.col("normal") & learned)
        for table in (training.windows, training.traces)
    )
    exam = pl.col("start").is_in(sorted(around | ordinary))
    return Split(
        windows=windows,
        traces=traces,
        exam_windows=training.windows.filter(exam),
        exam_traces=training.traces.filter(exam),
        questions=Questions(
            length=length,
            spans=spans,
            asked=frozenset(span.id for span in asked),
            around=frozenset(around),
            ordinary=frozenset(ordinary),
        ),
    )


def _enough(what: str, there: timedelta, least_hours: float) -> None:
    hours = there / timedelta(hours=1)
    if hours < least_hours:
        raise NotEnoughDataError(f"{hours:.1f} hours {what}, and {least_hours:g} are needed")


# ---------------------------------------------------------------- training


def _period(windows: pl.DataFrame, held_out_from: datetime) -> dict[str, Any]:
    return {
        "since": windows["start"].min().isoformat(),  # type: ignore[union-attr]
        "until": windows["end"].max().isoformat(),  # type: ignore[union-attr]
        "held_out_from": held_out_from.isoformat(),
    }


def train_windows(data: Split, settings: WindowSettings, out_dir: Path, digest: str) -> None:
    """The window model's files, as the detector loads them."""
    rows, cut = shop_windows.roles(data.windows, settings.train_share)
    services = sorted(rows.get_column("service").unique().to_list())
    for service in services:
        for role in (shop_windows.TRAIN, shop_windows.CALIBRATE):
            if rows.filter((pl.col("service") == service) & (pl.col("role") == role)).is_empty():
                raise NotEnoughDataError(f"{service} has no normal minutes to {role} on")
    models = {
        service: shop_windows.train_service(rows, service, shop_windows.DEPLOYED, settings)
        for service in services
    }
    trained = shop_windows.Trained(
        {shop_windows.DEPLOYED: models},
        {service: shop_windows.normal_of(model, rows) for service, model in models.items()},
        {
            "settings": asdict(settings),
            "window_s": int(data.questions.length.total_seconds()),
            "baseline": _period(data.windows, cut),
        },
    )
    check = pl.concat([data.windows, data.exam_windows])
    shop_windows.export_deployed(trained, out_dir, check, digest)


def train_traces(data: Split, settings: TraceSettings, out_dir: Path, digest: str) -> None:
    """The trace model's file, as the detector loads it. It has no threshold that would need
    minutes of its own, so it learns the patterns of all of them."""
    rows, cut = shop_traces.roles(data.traces, data.windows, settings.train_share)
    lookup = Lookup.fit(
        rows.filter(pl.col("role").is_in([shop_traces.TRAIN, shop_traces.CALIBRATE]))
    )
    if not lookup.patterns:
        raise NotEnoughDataError("no normal request to learn from")
    shop_traces.write_manifest(lookup, _period(data.windows, cut), out_dir, digest)


# ---------------------------------------------------------------- the exam


def examine_windows(model: FetchedWindows, data: Split) -> Exam:
    """A minute alerts if one of its services does. The time is the slowest service's."""
    alerted: set[datetime] = set()
    slowest = 0.0
    for service, entry in model.manifest["services"].items():
        own = data.exam_windows.filter(pl.col("service") == service)
        if own.is_empty():
            continue
        alerts = model.score(service, own) >= entry["threshold"]
        alerted |= set(own.filter(pl.Series(alerts, dtype=pl.Boolean))["start"])
        runtime = PCARuntime(model.folder / entry["file"], threads=1)  # as the detector's
        row = shop_windows.feature_matrix(own.head(1), shop_windows.keys_of(entry["features"]))
        slowest = max(slowest, _verdict_ms(partial(runtime.score_counts, row)))
    return examine(data.questions, alerted, slowest)


def examine_traces(model: FetchedTraces, data: Split) -> Exam:
    """A minute alerts if one of its requests does."""
    alerts = model.alerts(data.exam_traces)
    alerted = set(data.exam_traces.filter(pl.Series(alerts, dtype=pl.Boolean))["start"])
    lookup = model.lookup
    keys = data.exam_traces["keys"][0].to_list()
    return examine(
        data.questions, alerted, _verdict_ms(lambda: tuple(sorted(keys)) in lookup.patterns)
    )


def _manifest(folder: Path, model: Any) -> dict[str, Any]:
    manifest: dict[str, Any] = json.loads((folder / model.MANIFEST).read_text(encoding="utf-8"))
    return manifest


def _verdict_ms(verdict: Callable[[], object]) -> float:
    return float(np.percentile(time_calls(verdict, VERDICTS_TIMED), 95)) * 1000


# ---------------------------------------------------------------- all of it


@dataclass(frozen=True)
class Outcome:
    """What came of one model's challenger."""

    model: str
    folder: Path
    champion_version: int
    champion: Exam
    challenger: Exam
    decision: Decision
    version: int | None = None  # None: not registered

    def summary(self) -> dict[str, Any]:
        return {
            "passed": self.decision.passed,
            "why": self.decision.why,
            "version": self.version,
            "champion_version": self.champion_version,
            "challenger": self.challenger.summary(),
            "champion": self.champion.summary(),
        }

    def tags(self) -> dict[str, str]:
        """The exam and the decision, as the version's tags in MLflow."""
        exams = (("exam", self.challenger), ("champion", self.champion))
        return {
            "dataset": "the detector's minutes",
            "decision": "passed" if self.decision.passed else "rejected",
            "decision_why": self.decision.why,
            "champion_version": str(self.champion_version),
            **{
                f"{name}_{key}": f"{value:.6g}"
                for name, exam in exams
                for key, value in (
                    ("f1", exam.f1),
                    ("recall", exam.recall),
                    ("precision", exam.precision),
                    ("false_alarms_per_hour", exam.false_alarms_per_hour),
                    ("verdict_ms", exam.verdict_ms),
                )
            },
        }


def compete(
    data: Split,
    champions: tuple[FetchedWindows, FetchedTraces],
    work_dir: Path,
    settings: RetrainSettings,
    window_settings: WindowSettings,
    trace_settings: TraceSettings,
) -> list[Outcome]:
    """Trains a challenger for each model, and decides about it. Its files go to a folder of
    `work_dir`, named as the model."""
    windows, traces = work_dir / WINDOWS, work_dir / TRACES
    work_dir.mkdir(parents=True, exist_ok=True)
    data.windows.write_parquet(work_dir / "windows.parquet")
    data.traces.write_parquet(work_dir / "traces.parquet")
    train_windows(data, window_settings, windows, sha256(work_dir / "windows.parquet"))
    train_traces(data, trace_settings, traces, sha256(work_dir / "traces.parquet"))
    champion_windows, champion_traces = champions
    exams = (
        (WINDOWS, windows, champion_windows.version, examine_windows(champion_windows, data),
         examine_windows(FetchedWindows(0, {}, windows, _manifest(windows, shop_windows)), data)),
        (TRACES, traces, champion_traces.version, examine_traces(champion_traces, data),
         examine_traces(FetchedTraces(0, {}, _manifest(traces, shop_traces)), data)),
    )  # fmt: skip
    return [
        Outcome(name, folder, version, old, new, decide(old, new, settings.verdict_budget_ms))
        for name, folder, version, old, new in exams
    ]


def register(outcome: Outcome, *, uri: str) -> Outcome:
    """Registers a challenger as a version, whatever was decided: what was tried, and why it
    was turned down, is then on the Models page. Only one that passed gets the alias."""
    model = shop_windows if outcome.model == WINDOWS else shop_traces
    tags = model.version_tags(outcome.folder) | outcome.tags()
    version = register_folder(
        outcome.folder,
        name=outcome.model,
        description=model.DESCRIPTION,
        tags=tags,
        version_description=f"Made by the retraining: {outcome.decision.why}.",
        uri=uri,
        alias=CHALLENGER if outcome.decision.passed else None,
    )
    return replace(outcome, version=version)


def record(outcome: Outcome, database_url: str, *, uri: str) -> Outcome:
    """Registers a challenger, and stores what was decided as a model event. If it passed while
    an earlier one was still judging beside the champion, it takes that one's place."""
    earlier = aliases(outcome.model, uri=uri).get(CHALLENGER)
    outcome = register(outcome, uri=uri)
    version, decision = outcome.version, outcome.decision
    if version is None:
        raise RuntimeError(f"{outcome.model}: registered without a version")
    tags = version_tags(outcome.model, version, uri=uri)
    with told(database_url, outcome.model, "passed" if decision.passed else "rejected", version,
              sha256=tags["sha256"], detail=decision.why):  # fmt: skip
        pass
    if decision.passed and earlier not in (None, version, outcome.champion_version):
        _replaced(outcome.model, earlier, version, database_url, uri=uri)
    return outcome


def _replaced(model: str, earlier: int, by: int, database_url: str, *, uri: str) -> None:
    why = f"version {by} took its place before its trial was over"
    digest = version_tags(model, earlier, uri=uri).get("sha256")
    with told(database_url, model, "dropped", earlier, sha256=digest, detail=why):
        tag_version(model, earlier, {"shadow_decision": "dropped", "shadow_why": why}, uri=uri)


def fetch_champions(work_dir: Path, *, uri: str) -> tuple[FetchedWindows, FetchedTraces]:
    """The versions that run now, from MLflow."""
    from mlflow.exceptions import MlflowException

    folders = work_dir / "champion" / WINDOWS, work_dir / "champion" / TRACES
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
    try:
        return (
            shop_windows.fetch(CHAMPION, folders[0], uri=uri),
            shop_traces.fetch(CHAMPION, folders[1], uri=uri),
        )
    except MlflowException as error:
        raise NoChampionError(
            "MLflow has no champion to compare with: register the shop's models first"
            f" (`task ml:register-shop`) ({error.error_code})"
        ) from error


def retrain(
    database_url: str,
    work_dir: Path,
    *,
    uri: str,
    settings: RetrainSettings | None = None,
    window_settings: WindowSettings | None = None,
    trace_settings: TraceSettings | None = None,
    margin_s: int = DEFAULT_MARGIN_S,
    since: datetime | None = None,
    incidents_are_normal: bool = False,
    by: By = "hand",
    dry_run: bool = False,
) -> dict[str, Any]:
    """All of it, from platform-db to MLflow; returns the report, which also goes to
    `work_dir`. The run is recorded, with who asked for it (`by`, logad.runs). With `dry_run`
    nothing is registered or recorded."""
    settings = settings or RetrainSettings()
    with (
        nullcontext() if dry_run else alone(database_url),
        nullcontext(Run()) if dry_run else recorded(database_url, by) as run,
    ):
        if not server_is_up(uri):
            raise UnreachableError(
                "MLflow is not reachable (on a laptop, `task up PROFILES=ml` starts it)"
            )
        kept = read_training(database_url, margin_s, since)
        training = build_training(kept, incidents_are_normal=incidents_are_normal)
        data = split(kept, training, settings)
        for name in (WINDOWS, TRACES, "champion"):  # an earlier run's files are not this one's
            shutil.rmtree(work_dir / name, ignore_errors=True)
        outcomes = compete(
            data,
            fetch_champions(work_dir, uri=uri),
            work_dir,
            settings,
            window_settings or WindowSettings(),
            trace_settings or TraceSettings(),
        )
        if not dry_run:
            outcomes = [record(outcome, database_url, uri=uri) for outcome in outcomes]
        report = {
            "source": where(database_url),
            "since": kept.period.since.isoformat(),
            "until": kept.period.until.isoformat(),
            "incidents_are_normal": incidents_are_normal,
            "settings": asdict(settings),
            "training_minutes": data.windows.filter("normal").get_column("start").n_unique(),
            "ordinary_minutes": len(data.questions.ordinary),
            "faults": sorted(data.questions.asked),
            "models": {outcome.model: outcome.summary() for outcome in outcomes},
        }
        write_json(work_dir / REPORT, report)
        run.detail = basis(report)
        run.results = [
            {
                "model": outcome.model,
                "version": outcome.version,
                "champion_version": outcome.champion_version,
                "passed": outcome.decision.passed,
                "why": outcome.decision.why,
            }
            for outcome in outcomes
        ]
    return report


def basis(report: Mapping[str, Any]) -> str:
    """What a report's models were trained and tried on, in words."""
    return (
        f"trained on {report['training_minutes'] / 60:.1f} hours of normal traffic; tried on"
        f" {report['ordinary_minutes'] / 60:.1f} other hours and {len(report['faults'])} faults"
    )
