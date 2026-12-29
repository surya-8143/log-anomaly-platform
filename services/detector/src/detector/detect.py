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

**Lines can come from several sources** (Kafka partitions, ADR 0037), each in its own
order, read at its own speed. Then the time is that of the source furthest behind: a
source still being read holds the clock back, so one read ahead closes no window early.
A source's time is the later of its latest line and its latest **progress marker**
(:meth:`Detector.progress`, ADR 0039): its writer's word that every line it had read by
then is in the source. So a source whose services went silent still moves on, and one
whose lines are still on their way holds the clock until they are read, as its marker
comes after them. Nothing is judged until every source has been heard from, by a line
or a marker, and a line has come. Lines that come before then wait, so the first window
is the one after the earliest of them. The watermark never goes back.

As in training (ADR 0033, 0034), some data is not judged:

- **The first window** after the detector starts (it may hold only part of its lines)
  and every trace with a line before the end of it.
- **A window in which no service wrote anything.** Then the pipeline was not running,
  which says nothing about the shop (``logad export`` leaves such windows out too).

Lines are delivered at least once: a line seen twice (the same event ID) counts once. A
line that comes after its window has closed, or after its trace was judged, is counted
as late and left out.

**What becomes due is found in queues** (ADR 0075), never by looking at every open
trace and remembered ID after each line, which made a line's cost grow with the traffic
of the last 10 minutes. Each queue is a heap of (time, trace ID): when an open trace is
due, and when a remembered ID may be forgotten. Every open trace and remembered ID has
one entry, at or before its real time, so nothing due is missed and the verdicts are
the same as looking at everything. An entry may be early, as a trace's last line can
move later after it was queued: one that comes up is checked against the trace as it
is now, and queued again at its real time if it is not due yet. The only stale entries
are those of traces dropped in the warm-up; each comes up before its ID can be
forgotten (``remember_traces`` covers ``trace_idle``), so an ID never has two.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from detector.lines import Line
from detector.models import Models
from detector.training import TrainingData, TrainingMinute
from detector.windows import ServiceWindow, window_start

UNSEEN_SHOWN = 3  # how many of a window's unseen keys a WindowScore names
#: The only source of a detector made without a list of them (tests and replays).
ONE_SOURCE = "all"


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
    counts: Mapping[str, int] = field(default_factory=dict, hash=False)  # its lines, by key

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


@dataclass(frozen=True)
class Held:
    """What the detector keeps in memory now (:meth:`Detector.held`). Each part is let
    go once it is final, so it depends on the traffic's rate, not on how long it ran."""

    windows: int  # open windows: the minutes the watermark has not passed yet
    window_lines: int  # the lines in them
    traces: int  # open traces: not idle for `trace_idle` yet
    trace_lines: int  # the lines in them
    remembered: int  # IDs of judged or skipped traces, kept for `remember_traces`
    waiting: int  # lines kept until every source is heard from
    queued: int  # entries in the queues of when traces are due and forgotten
    training: int = 0  # minutes kept for the training, not taken yet


#: A queue (heap) of (time, trace ID): when an open trace is due, or an ID may be
#: forgotten. One entry per trace, at or before its real time (ADR 0075).
_Queue = list[tuple[datetime, str]]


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
    """Where the detector is in the lines' time; made once every source is heard from."""

    scoring_from: datetime  # the first window that is judged
    closed_before: datetime  # every window before it is closed
    watermark: datetime | None = None  # everything before it is final


class UnknownSourceError(KeyError):
    """A line or a message came from a source the detector was not made with."""


class WindowLengthChangedError(ValueError):
    """New models were trained on a different window length: the open windows would be
    wrong, so the detector must start again."""


class Detector:
    """Feed it lines with :meth:`add`; it returns what became final with each one.

    `sources` names where lines come from (Kafka partitions); the default is a single
    one, for lines in one stream, such as a recorded export. With `keep_training` it also
    keeps what training needs of every minute (ADR 0104), until :meth:`take_training`."""

    def __init__(
        self,
        models: Models,
        settings: DetectorSettings | None = None,
        sources: Iterable[str] = (ONE_SOURCE,),
        *,
        keep_training: bool = False,
    ) -> None:
        self._models = models
        self._training = TrainingData(models.windows.window) if keep_training else None
        self.settings = settings or DetectorSettings()
        self.stats = Stats()
        # Each source's time: the later of its latest line and its latest progress
        # marker; None until it is heard from.
        self._sources: dict[str, datetime | None] = dict.fromkeys(sources)
        if not self._sources:
            raise ValueError("a detector needs at least one source")
        self._waiting: list[Line] = []  # lines that came before every source was heard from
        self._clock: _Clock | None = None
        self._windows: dict[datetime, _OpenWindow] = {}
        self._traces: dict[str, _OpenTrace] = {}
        self._judged: dict[str, datetime] = {}  # trace ID -> its last line
        self._skipped: dict[str, datetime] = {}  # trace ID -> its last line seen
        self._due: _Queue = []  # open traces, by their last line plus trace_idle
        self._judged_queue: _Queue = []  # judged traces' IDs, by their last line
        self._skipped_queue: _Queue = []  # skipped traces' IDs, by their last line seen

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
        """The time of the source furthest behind minus the lateness: everything before
        it is final. None until every source is heard from."""
        return None if self._clock is None else self._clock.watermark

    @property
    def scoring_from(self) -> datetime | None:
        return None if self._clock is None else self._clock.scoring_from

    @property
    def judged_until(self) -> datetime | None:
        """Every verdict up to it is made: each window ending at or before it is closed,
        and each trace whose last line is at or before it is judged (ADR 0040). None
        until the clock starts."""
        clock = self._clock
        if clock is None or clock.watermark is None:
            return None
        return min(clock.closed_before, clock.watermark - self.settings.trace_idle)

    # ---------------------------------------------------------------- lines

    @property
    def sources(self) -> tuple[str, ...]:
        return tuple(self._sources)

    @property
    def waiting(self) -> int:
        """Lines kept until every source is heard from."""
        return len(self._waiting)

    def add(self, line: Line, source: str = ONE_SOURCE) -> list[Finding]:
        """Take one line from `source`; return the windows and anomalous traces it made
        final."""
        self._move(source, line.time)
        self.stats.lines += 1
        if self._clock is None:
            self._waiting.append(line)
            return list(self._start())
        self._place(line, self._clock)
        return list(self._advance(self._clock))

    def progress(self, source: str, latest: datetime) -> list[Finding]:
        """A progress marker from `source` (ADR 0039): every line its writer had read,
        the latest of them written at `latest`, is in the source before the marker. So
        the source is at `latest` at least, with lines of its own or none. Returns what
        that made final."""
        self._move(source, latest)
        if self._clock is None:
            return list(self._start())
        return list(self._advance(self._clock))

    def _move(self, source: str, time: datetime) -> None:
        """Moves `source` on to `time`; never back."""
        if source not in self._sources:
            raise UnknownSourceError(f"no source {source!r}; there are {self.sources}")
        now = self._sources[source]
        self._sources[source] = time if now is None else max(now, time)

    def _start(self) -> Iterator[Finding]:
        """Once every source is heard from and a line has come: the clock starts at the
        earliest line, and the lines kept until now are taken."""
        if not self._waiting or self._time() is None:
            return
        first = window_start(min(line.time for line in self._waiting), self.window)
        clock = _Clock(scoring_from=first + self.window, closed_before=first + self.window)
        self._clock = clock
        waiting, self._waiting = self._waiting, []
        for line in waiting:
            self._place(line, clock)
        yield from self._advance(clock)

    def _place(self, line: Line, clock: _Clock) -> None:
        if line.time < clock.scoring_from:
            self._warmup(line)
        else:
            self._take(line, clock)

    def _time(self) -> datetime | None:
        """The time of the source furthest behind; None until every source is heard from."""
        times = [time for time in self._sources.values() if time is not None]
        return min(times) if len(times) == len(self._sources) else None

    def _warmup(self, line: Line) -> None:
        self.stats.warmup_lines += 1
        if line.trace_id is None:
            return
        # A trace with a line in the warm-up is judged by none of its lines.
        trace = self._traces.pop(line.trace_id, None)  # its entry in `_due` goes stale
        if trace is not None or line.trace_id not in self._skipped:
            self.stats.traces_skipped += 1
        seen = [line.time, self._skipped.get(line.trace_id, line.time)]
        if trace is not None:
            seen.append(trace.last)
        if line.trace_id not in self._skipped:
            heapq.heappush(self._skipped_queue, (max(seen), line.trace_id))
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
            heapq.heappush(self._due, (line.time + self.settings.trace_idle, trace_id))

    # ---------------------------------------------------------------- what becomes final

    def _advance(self, clock: _Clock) -> Iterator[Finding]:
        time = self._time()
        if time is None:
            return
        watermark = time - self.settings.lateness
        if clock.watermark is not None:
            watermark = max(watermark, clock.watermark)  # it never goes back
        clock.watermark = watermark
        closing = window_start(watermark, self.window)
        while clock.closed_before < closing:
            yield from self._close(clock.closed_before)
            clock.closed_before += self.window
        for trace_id in sorted(self._done(watermark), key=lambda t: (self._traces[t].first, t)):
            trace = self._traces.pop(trace_id)
            self._judged[trace_id] = trace.last
            heapq.heappush(self._judged_queue, (trace.last, trace_id))
            anomaly = self._judge(trace_id, trace)
            if anomaly is not None:
                yield anomaly
        forget = watermark - self.settings.remember_traces
        _forget(self._judged, self._judged_queue, forget)
        _forget(self._skipped, self._skipped_queue, forget)

    def _done(self, watermark: datetime) -> list[str]:
        """The open traces whose last line is `trace_idle` or more before `watermark`."""
        idle, due, done = self.settings.trace_idle, self._due, []
        while due and due[0][0] <= watermark:
            _, trace_id = heapq.heappop(due)
            trace = self._traces.get(trace_id)
            if trace is None:
                continue  # dropped in the warm-up: the entry was stale
            if trace.last + idle <= watermark:
                done.append(trace_id)
            else:  # a later line came: queued again at its real time
                heapq.heappush(due, (trace.last + idle, trace_id))
        return done

    def _close(self, start: datetime) -> Iterator[WindowScore]:
        window = self._windows.pop(start, None)
        if window is None:
            self.stats.windows_silent += 1  # nothing at all was written: not scored
            return
        models = self._models
        end = start + self.window
        if self._training is not None:
            for service in models.windows.services.keys() | window.services.keys():
                wrote = window.services.get(service, ServiceWindow())
                self._training.window(service, start, wrote)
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
                counts=dict(lines.keys),
            )
            self.stats.windows_scored += 1
            self.stats.windows_alerting += result.alert
            yield result

    def _judge(self, trace_id: str, trace: _OpenTrace) -> TraceAnomaly | None:
        lines = sorted(trace.lines, key=lambda line: (line.time, line.service, line.event_id))
        keys = tuple(line.key for line in lines)
        errors = sum(line.is_error for line in lines)
        verdict = self._models.traces.check(keys)
        self.stats.traces_checked += 1
        if self._training is not None:
            self._training.trace(trace.last, verdict.pattern, errors)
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
            errors=errors,
            model_version=self._models.trace_version,
        )

    # ---------------------------------------------------------------- for the training

    def take_training(self) -> list[TrainingMinute]:
        """The minutes that have become final since the last call, for the training."""
        return [] if self._training is None else self._training.take(self.judged_until)

    # ---------------------------------------------------------------- for tests and replays

    def pending(self) -> tuple[int, int]:
        """How many windows and traces are still open."""
        return len(self._windows), len(self._traces)

    def held(self) -> Held:
        """Everything kept in memory, counted."""
        return Held(
            windows=len(self._windows),
            window_lines=sum(len(w.event_ids) for w in self._windows.values()),
            traces=len(self._traces),
            trace_lines=sum(len(t.lines) for t in self._traces.values()),
            remembered=len(self._judged) + len(self._skipped),
            waiting=len(self._waiting),
            queued=len(self._due) + len(self._judged_queue) + len(self._skipped_queue),
            training=0 if self._training is None else len(self._training),
        )


def _forget(remembered: dict[str, datetime], queue: _Queue, before: datetime) -> None:
    """Lets go of every remembered ID whose last line is before `before`."""
    while queue and queue[0][0] < before:
        _, trace_id = heapq.heappop(queue)
        last = remembered[trace_id]  # an ID's only entry: it is still remembered
        if last < before:
            del remembered[trace_id]
        else:  # a later line came: queued again at its real time
            heapq.heappush(queue, (last, trace_id))
