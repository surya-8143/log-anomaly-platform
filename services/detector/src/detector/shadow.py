"""The challengers: new versions that judge beside the champions and alert nobody (ADR 0106).

The retraining gives a version that passed its exam the alias ``challenger`` (``logad
retrain``, ADR 0105). An exam is about the past, though, and was written by the program that
trained the version. So before it may run, it judges the shop's minutes here for a day:

- **Following:** every so often the registry is asked for the alias ``challenger`` of both
  models. A version it points at is fetched, checked like a champion, and is then on
  **trial**. A trial ends when the alias has gone, or the version has become the champion.
- **Judging:** the challenger gets each minute once it is final, in the form it is kept for
  the training (training.py), after the champion's verdicts are stored and sent. The champion
  judges it again in the same way, so both answer about the same minute with the same code.
  What the two say is one :class:`ShadowMinute`: a row in ``detector.shadow_minutes``, and
  nothing else. No anomaly is made of it.
- **Failing:** whatever goes wrong with a challenger, detection goes on. A version that fails
  its checks, or while it judges, is **refused**: its trial is over, and is not tried again.

``logad promote`` compares the two on these rows after a day, and moves the alias
``champion`` or not. The detector then swaps as for any new champion (champion.py).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from detector import metrics
from detector.champion import (
    CHALLENGER,
    TRACES,
    WINDOWS,
    Copies,
    Registry,
    RegistryError,
    Version,
    VersionError,
)
from detector.model_events import Kind, ModelEvent, reason, wall_clock
from detector.models import ModelError, Models, TraceModel, WindowModel
from detector.training import TrainingMinute
from detector.windows import ServiceWindow
from py_common.logs import get_logger

logger = get_logger()

SILENT = ServiceWindow()  # a service's minute without a line


@dataclass(frozen=True)
class ShadowMinute:
    """What a challenger and its champion say of one minute."""

    start_at: datetime
    model: str  # shop_windows or shop_traces
    version: int  # the challenger's
    champion_version: int  # the one that runs
    end_at: datetime
    # By the challenger: services (shop_windows) or requests (shop_traces, 0 if none ended).
    judged: int
    alerts: int  # how many of them it would have alerted about
    champion_alerts: int
    verdict_ms: float  # how long one of the challenger's verdicts took, on average


@dataclass(frozen=True)
class Said:
    """One model's verdicts on one minute."""

    judged: int
    alerts: int
    verdicts: int  # looked up or scored: a pattern counts once, however many requests had it


def say(model: WindowModel | TraceModel, minute: TrainingMinute) -> Said:
    """What `model` says of a minute, as the core would have (detect.py): every service it
    knows is scored, a silent one too, and every pattern of the minute's traces looked up."""
    if isinstance(model, TraceModel):
        alerts = [traces.traces for traces in minute.traces if model.check(traces.pattern).alert]
        return Said(sum(traces.traces for traces in minute.traces), sum(alerts), len(minute.traces))
    wrote = {window.service: window for window in minute.windows}
    alerting = 0
    for service, one in model.services.items():
        score = float(one.scores([wrote.get(service, SILENT).row(one.keys)])[0])
        if not math.isfinite(score):  # it would never alert, whatever happens
            raise ModelError(f"{service}: a score of {score} at {minute.start.isoformat()}")
        alerting += score >= one.threshold
    return Said(len(model.services), alerting, len(model.services))


@dataclass(frozen=True)
class _Trial:
    version: Version
    model: WindowModel | TraceModel


def _running(models: Models, name: str) -> tuple[int | None, WindowModel | TraceModel]:
    if name == TRACES:
        return models.trace_version, models.traces
    return models.window_version, models.windows


class Shadow:
    """The versions on trial, one a model at most, with their copies in `cache`."""

    def __init__(
        self, registry: Registry, cache: Path, clock: Callable[[], datetime] = wall_clock
    ) -> None:
        self._registry = registry
        self._copies = Copies(registry, cache)
        self._clock = clock
        self._trials: dict[str, _Trial] = {}
        self._refused: set[tuple[str, int]] = set()
        self._events: list[ModelEvent] = []

    @property
    def versions(self) -> dict[str, int]:
        """Each model's version on trial."""
        return {name: trial.version.number for name, trial in self._trials.items()}

    def take_events(self) -> list[ModelEvent]:
        """What happened to the challengers since the last call, oldest first."""
        events, self._events = self._events, []
        return events

    # ---------------------------------------------------------------- following

    def check(self, running: Models) -> None:
        """Begins and ends the trials as the alias says now. While the registry cannot be
        asked, they stay as they are."""
        for name in (TRACES, WINDOWS):
            try:
                self._follow(self._registry.find(name, CHALLENGER), name, running)
            except RegistryError as exc:
                metrics.REGISTRY_ERRORS.inc()
                logger.warning("challenger not known: its trial stays as it is", model=name,
                               err=str(exc))  # fmt: skip

    def _follow(self, version: Version | None, name: str, running: Models) -> None:
        champion, _ = _running(running, name)
        if version is None or version.number == champion or self._was_refused(version):
            self._end(name)
            return
        trial = self._trials.get(name)
        if trial is not None and trial.version.number == version.number:
            return
        self._end(name)  # an earlier challenger's: this one has taken its place
        try:
            model = _load(version, self._copies.fetch(version), running)
            self._copies.keep_only(version)
        except RegistryError:  # tried again at the next check
            raise
        except Exception as exc:  # a bad version must not stop detection
            self._refuse(version, exc)
            return
        self._trials[name] = _Trial(version, model)
        metrics.CHALLENGER_VERSION.labels(model=name).set(version.number)
        logger.info("challenger on trial", model=name, version=version.number, champion=champion)
        self._event(version, "shadow", f"beside version {champion}")

    def _end(self, name: str) -> None:
        trial = self._trials.pop(name, None)
        if trial is not None:
            metrics.CHALLENGER_VERSION.remove(name)
            logger.info("challenger's trial over", model=name, version=trial.version.number)

    def _was_refused(self, version: Version) -> bool:
        return (version.name, version.number) in self._refused

    def _refuse(self, version: Version, exc: Exception) -> None:
        self._refused.add((version.name, version.number))
        metrics.VERSIONS_REFUSED.labels(model=version.name).inc()
        logger.error("challenger refused", model=version.name, version=version.number,
                     err=str(exc))  # fmt: skip
        self._event(version, "refused", reason(exc))

    def _event(self, version: Version, kind: Kind, detail: str) -> None:
        self._events.append(
            ModelEvent(self._clock(), version.name, kind, version.number, version.sha256,
                       detail=detail)
        )  # fmt: skip

    # ---------------------------------------------------------------- judging

    def judge(self, running: Models, minutes: Sequence[TrainingMinute]) -> list[ShadowMinute]:
        """What each challenger, and the champion `running` beside it, say of the minutes. One
        that fails is refused, and says nothing about any of them."""
        found: list[ShadowMinute] = []
        for name, trial in list(self._trials.items()):
            try:
                said = [
                    one
                    for minute in minutes
                    if (one := self._minute(trial, running, minute)) is not None
                ]
            except Exception as exc:  # a bad version must not stop detection
                self._end(name)
                self._refuse(trial.version, exc)
                continue
            found += said
            metrics.SHADOW_MINUTES.labels(model=name).inc(len(said))
            for by, alerts in (
                ("challenger", [one.alerts for one in said]),
                ("champion", [one.champion_alerts for one in said]),
            ):
                metrics.SHADOW_ALERTS.labels(model=name, by=by).inc(sum(n > 0 for n in alerts))
        return found

    @staticmethod
    def _minute(trial: _Trial, running: Models, minute: TrainingMinute) -> ShadowMinute | None:
        """None if nobody wrote anything in the minute: such a one is not judged (detect.py)."""
        number, model = _running(running, trial.version.name)
        if not minute.windows or number is None:
            return None
        started = time.perf_counter()
        challenger = say(trial.model, minute)
        took = time.perf_counter() - started
        return ShadowMinute(
            start_at=minute.start,
            model=trial.version.name,
            version=trial.version.number,
            champion_version=number,
            end_at=minute.start + running.windows.window,
            judged=challenger.judged,
            alerts=challenger.alerts,
            champion_alerts=say(model, minute).alerts,
            verdict_ms=took * 1_000 / max(challenger.verdicts, 1),
        )


def _load(version: Version, folder: Path, running: Models) -> WindowModel | TraceModel:
    if version.name == TRACES:
        return TraceModel.load(folder)
    model = WindowModel.load(folder)
    if model.window != running.windows.window:
        raise VersionError(
            f"made for windows of {model.window}, and the champion's are {running.windows.window}"
        )
    return model
