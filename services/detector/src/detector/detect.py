"""The detector's core: lines in, verdicts out (ADR 0035).

Every line goes into two places:

- **its trace** (one request, through every service), if it has a trace ID. A trace is
  finished once no line of it has come for ``trace_idle``; then its keys, sorted, are
  looked up in the trace model. An unknown pattern is a :class:`TraceAnomaly`.
- **its service's window** (a whole minute). When a window closes, every service the
  window model knows gets a row, a silent one too, and a score: a :class:`WindowScore`,
  which alerts at or above the service's threshold.

**Time is the lines' own,** never the clock's. The detector keeps the latest line time
it has seen; the **watermark** is that time minus ``lateness``. A window closes once the
watermark reaches its end, and a trace is finished once the watermark is ``trace_idle``
past its last line. So a backlog read after a restart lands in the right windows, and
replaying a recorded export gives exactly what ``logad`` computes from it in one go.

As in training (ADR 0033, 0034), some data is not judged:

- **The first window** after the detector starts (it may hold only part of its lines)
  and every trace with a line before the end of it.
- **A window in which no service wrote anything.** Then the pipeline was not running,
  which says nothing about the shop (``logad export`` leaves such windows out too).

Lines are delivered at least once: a line seen twice (the same event ID) counts once. A
line that comes after its window has closed, or after its trace was judged, is counted
as late and left out.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from detector.lines import Line
from detector.models import Models
from detector.windows import ServiceWindow, window_start

UNSEEN_SHOWN = 3  # how many of a window's unseen keys a WindowScore names


@dataclass(frozen=True)
class DetectorSettings:
    #: How far behind the latest line a line may arrive and still count (lines of
    #: different services come through different partitions, at different speeds).
    lateness: timedelta = timedelta(seconds=15)
    #: A trace is finished when no line of it has come for this long. The shop's
    #: requests take at most about 3 s end to end (its longest timeout is 2 s).
    trace_idle: timedelta = timedelta(seconds=5)
    #: How long a judged or skipped trace's ID is remembered, so that a late line of it
    #: is not taken for a new trace.
    remember_traces: timedelta = timedelta(minutes=10)

    def __post_init__(self) -> None:
        if self.lateness < timedelta(0) or self.trace_idle <= timedelta(0):
            raise ValueError("lateness must be 0 or more, and trace_idle more than 0")
        if self.remember_traces < self.lateness + self.trace_idle:
            raise ValueError("remember_traces must cover lateness + trace_idle")


@dataclass(frozen=True)
class WindowScore:
    """One service's window, scored. Every scored window is one, not only alerts."""

    service: str
    start: datetime
    end: datetime
    score: float
    threshold: float
    lines: int
    errors: int
    unseen: tuple[tuple[str, int], ...]  # its most common keys never seen in training
    model_version: int | None

    @property
    def alert(self) -> bool:
        return self.score >= self.threshold


@dataclass(frozen=True)
class TraceAnomaly:
    """A finished trace whose pattern is not one of the known patterns."""

    trace_id: str
    start: datetime
    end: datetime
    services: tuple[str, ...]  # in the order they first wrote
    keys: tuple[str, ...]  # in time order
    new_keys: tuple[str, ...]  # keys no normal training trace wrote
    errors: int
    model_version: int | None


Finding = WindowScore | TraceAnomaly


@dataclass
class Stats:
    """What the detector has done since it started (metrics read these)."""

    lines: int = 0
    duplicates: int = 0
    warmup_lines: int = 0
    late_lines: int = 0  # came after their window closed
    late_trace_lines: int = 0  # came after their trace was judged
    windows_scored: int = 0
    windows_alerting: int = 0
    windows_silent: int = 0  # no service wrote anything: not scored
    traces_checked: int = 0
    traces_alerting: int = 0
    traces_skipped: int = 0  # began before the first window that is judged


@dataclass
class _OpenWindow:
    services: dict[str, ServiceWindow] = field(default_factory=dict)
    event_ids: set[str] = field(default_factory=set)


@dataclass
class _OpenTrace:
    first: datetime
    last: datetime
    lines: list[Line] = field(default_factory=list)
    event_ids: set[str] = field(default_factory=set)

    def add(self, line: Line) -> None:
        if line.event_id in self.event_ids:
            return
        self.event_ids.add(line.event_id)
        self.lines.append(line)
        self.first = min(self.first, line.time)
        self.last = max(self.last, line.time)


@dataclass
class _Clock:
    """Where the detector is in the lines' time; made at the first line."""

    scoring_from: datetime  # the first window that is judged
    closed_before: datetime  # every window before it is closed
    latest: datetime  # the latest line time seen


class WindowLengthChangedError(ValueError):
    """New models were trained on a different window length: the open windows would be
    wrong, so the detector must start again."""


class Detector:
    """Feed it lines with :meth:`add`; it returns what became final with each one."""

    def __init__(self, models: Models, settings: DetectorSettings | None = None) -> None:
        self._models = models
        self.settings = settings or DetectorSettings()
        self.stats = Stats()
        self._clock: _Clock | None = None
        self._windows: dict[datetime, _OpenWindow] = {}
        self._traces: dict[str, _OpenTrace] = {}
        self._judged: dict[str, datetime] = {}  # trace ID -> its last line
        self._skipped: dict[str, datetime] = {}  # trace ID -> its last line seen

    # ---------------------------------------------------------------- models

    @property
    def models(self) -> Models:
        return self._models

    def swap(self, models: Models) -> None:
        """Use `models` from now on (a new champion). Open windows and traces are judged
        by the models loaded when they close."""
        if models.windows.window != self._models.windows.window:
            raise WindowLengthChangedError(
                f"the window model changed from {self._models.windows.window} to"
                f" {models.windows.window} windows"
            )
        self._models = models

    @property
    def window(self) -> timedelta:
        return self._models.windows.window

    # ---------------------------------------------------------------- time

    @property
    def watermark(self) -> datetime | None:
        """The latest line time minus the lateness: everything before it is final."""
        return None if self._clock is None else self._clock.latest - self.settings.lateness

    @property
    def scoring_from(self) -> datetime | None:
        return None if self._clock is None else self._clock.scoring_from

    # ---------------------------------------------------------------- lines

    def add(self, line: Line) -> list[Finding]:
        """Take one line; return the windows and anomalous traces it made final."""
        self.stats.lines += 1
        if self._clock is None:
            first = window_start(line.time, self.window) + self.window
            self._clock = _Clock(scoring_from=first, closed_before=first, latest=line.time)
        clock = self._clock
        if line.time < clock.scoring_from:
            self._warmup(line)
        else:
            self._take(line, clock)
        clock.latest = max(clock.latest, line.time)
        return list(self._advance(clock))

    def _warmup(self, line: Line) -> None:
        self.stats.warmup_lines += 1
        if line.trace_id is None:
            return
        # A trace with a line in the warm-up is judged by none of its lines.
        trace = self._traces.pop(line.trace_id, None)
        if trace is not None or line.trace_id not in self._skipped:
            self.stats.traces_skipped += 1
        seen = [line.time, self._skipped.get(line.trace_id, line.time)]
        if trace is not None:
            seen.append(trace.last)
        self._skipped[line.trace_id] = max(seen)

    def _take(self, line: Line, clock: _Clock) -> None:
        start = window_start(line.time, self.window)
        if start < clock.closed_before:
            self.stats.late_lines += 1  # its window was scored without it
        else:
            window = self._windows.setdefault(start, _OpenWindow())
            if line.event_id in window.event_ids:
                self.stats.duplicates += 1
                return
            window.event_ids.add(line.event_id)
            window.services.setdefault(line.service, ServiceWindow()).add(line)
        if line.trace_id is not None:
            self._take_trace_line(line, line.trace_id)

    def _take_trace_line(self, line: Line, trace_id: str) -> None:
        if trace_id in self._skipped:
            self._skipped[trace_id] = max(self._skipped[trace_id], line.time)
        elif trace_id in self._judged:
            self.stats.late_trace_lines += 1
        elif (trace := self._traces.get(trace_id)) is not None:
            if line.event_id in trace.event_ids:
                self.stats.duplicates += 1
            trace.add(line)
        else:
            trace = _OpenTrace(first=line.time, last=line.time)
            trace.add(line)
            self._traces[trace_id] = trace

    # ---------------------------------------------------------------- what becomes final

    def _advance(self, clock: _Clock) -> Iterator[Finding]:
        watermark = clock.latest - self.settings.lateness
        closing = window_start(watermark, self.window)
        while clock.closed_before < closing:
            yield from self._close(clock.closed_before)
            clock.closed_before += self.window
        idle = self.settings.trace_idle
        done = [tid for tid, t in self._traces.items() if t.last + idle <= watermark]
        for trace_id in sorted(done, key=lambda tid: (self._traces[tid].first, tid)):
            trace = self._traces.pop(trace_id)
            self._judged[trace_id] = trace.last
            anomaly = self._judge(trace_id, trace)
            if anomaly is not None:
                yield anomaly
        forget = watermark - self.settings.remember_traces
        for remembered in (self._judged, self._skipped):
            for trace_id in [tid for tid, last in remembered.items() if last < forget]:
                del remembered[trace_id]

    def _close(self, start: datetime) -> Iterator[WindowScore]:
        window = self._windows.pop(start, None)
        if window is None:
            self.stats.windows_silent += 1  # nothing at all was written: not scored
            return
        models = self._models
        end = start + self.window
        for service, model in models.windows.services.items():
            lines = window.services.get(service, ServiceWindow())
            score = float(model.scores(np.atleast_2d(lines.row(model.keys)))[0])
            unseen = sorted(lines.unseen(model.keys).items(), key=lambda kv: (-kv[1], kv[0]))
            result = WindowScore(
                service=service,
                start=start,
                end=end,
                score=score,
                threshold=model.threshold,
                lines=lines.lines,
                errors=lines.errors,
                unseen=tuple(unseen[:UNSEEN_SHOWN]),
                model_version=models.window_version,
            )
            self.stats.windows_scored += 1
            self.stats.windows_alerting += result.alert
            yield result

    def _judge(self, trace_id: str, trace: _OpenTrace) -> TraceAnomaly | None:
        lines = sorted(trace.lines, key=lambda line: (line.time, line.service, line.event_id))
        keys = tuple(line.key for line in lines)
        verdict = self._models.traces.check(keys)
        self.stats.traces_checked += 1
        if not verdict.alert:
            return None
        self.stats.traces_alerting += 1
        return TraceAnomaly(
            trace_id=trace_id,
            start=trace.first,
            end=trace.last,
            services=tuple(dict.fromkeys(line.service for line in lines)),
            keys=keys,
            new_keys=verdict.new_keys,
            errors=sum(line.is_error for line in lines),
            model_version=self._models.trace_version,
        )

    # ---------------------------------------------------------------- for tests and replays

    def pending(self) -> tuple[int, int]:
        """How many windows and traces are still open."""
        return len(self._windows), len(self._traces)
