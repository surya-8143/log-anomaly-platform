"""What the next models learn from (ADR 0104).

Log lines are kept for a week (ADR 0028); models are trained on more than that. So the
detector keeps what training needs of every minute it judged, which is far smaller than
the lines and has none of their IDs or names, only which kinds of line there were:

- **each service's minute** (:class:`TrainingWindow`): how many lines of each key, and the
  counts and request times that are the window model's other features. A service the model
  does not know is kept too, or no model could ever learn it;
- **each pattern of the minute's traces** (:class:`TrainingTraces`): how many traces whose
  last line is in it had that pattern. Nothing is sampled: the shop has some 20 patterns, so
  counting them all takes less room than a sample, and the rare ones are all there.

``tests/test_parity.py`` requires both to be what ``logad export`` says of the same lines.

Nothing here says whether a minute was normal: a fault or an incident may be known only
later, so ``logad training-data`` decides it when it reads them.

A minute is handed out once it is final (`Detector.judged_until`) and stored whole, or not at
all: a restart loses the open minute, and training leaves out the minutes next to a gap.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from detector.windows import Row, ServiceWindow, feature_row, window_start


@dataclass(frozen=True)
class TrainingWindow:
    """One service's minute. The request times are None if it had no request with one."""

    service: str
    start: datetime
    end: datetime
    keys: Mapping[str, int] = field(hash=False)  # how many lines of each
    lines: int
    errors: int
    warnings: int
    requests: int
    server_errors: int
    duration_p50_ms: float | None
    duration_p95_ms: float | None
    duration_max_ms: float | None

    def row(self, keys: Sequence[str]) -> Row:
        """The features of a model trained on `keys`, the same as ``ServiceWindow.row``'s."""
        counts = [self.lines, self.errors, self.warnings, self.requests, self.server_errors]
        times = (self.duration_p50_ms, self.duration_p95_ms, self.duration_max_ms)
        return feature_row(keys, self.keys, counts, [ms or 0.0 for ms in times])


@dataclass(frozen=True)
class TrainingTraces:
    """The traces of one pattern whose last line is in one minute."""

    start: datetime
    pattern: tuple[str, ...]  # their keys, sorted, as the trace model knows them (ADR 0034)
    traces: int
    errors: int  # error lines in each of them


@dataclass(frozen=True)
class TrainingMinute:
    """Everything training needs of one minute."""

    start: datetime
    windows: tuple[TrainingWindow, ...]  # by service
    traces: tuple[TrainingTraces, ...]  # the most common first


class TrainingData:
    """The minutes not final yet. The core tells it of each window it closes and each trace
    it judges; :meth:`take` hands out the minutes that have become final."""

    def __init__(self, length: timedelta) -> None:
        self._length = length
        self._windows: dict[datetime, list[TrainingWindow]] = {}
        # A pattern's error lines are always as many: a key names its line's level.
        self._traces: dict[datetime, Counter[tuple[tuple[str, ...], int]]] = {}
        self._taken: datetime | None = None  # the minutes that end at or before it are gone

    def window(self, service: str, start: datetime, wrote: ServiceWindow) -> None:
        p50, p95, longest = wrote.duration_ms or (None, None, None)
        window = TrainingWindow(
            service=service,
            start=start,
            end=start + self._length,
            keys=dict(wrote.keys),
            lines=wrote.lines,
            errors=wrote.errors,
            warnings=wrote.warnings,
            requests=wrote.requests,
            server_errors=wrote.server_errors,
            duration_p50_ms=p50,
            duration_p95_ms=p95,
            duration_max_ms=longest,
        )
        self._windows.setdefault(start, []).append(window)

    def trace(self, last: datetime, pattern: tuple[str, ...], errors: int) -> None:
        """A judged trace whose last line was written at `last`. One of a minute handed out
        before is left out: its lines came so late that it was judged by the first of them."""
        minute = window_start(last, self._length)
        if self._taken is not None and minute + self._length <= self._taken:
            return
        self._traces.setdefault(minute, Counter())[pattern, errors] += 1

    def take(self, until: datetime | None) -> list[TrainingMinute]:
        """The minutes that end at or before `until` (everything before it is judged), the
        earliest first; each only once."""
        if until is None:
            return []
        self._taken = until
        minutes = sorted(self._windows.keys() | self._traces.keys())
        return [
            TrainingMinute(
                start,
                tuple(sorted(self._windows.pop(start, []), key=lambda w: w.service)),
                tuple(
                    TrainingTraces(start, pattern, traces, errors)
                    for (pattern, errors), traces in self._traces.pop(
                        start, Counter()
                    ).most_common()
                ),
            )
            for start in minutes
            if start + self._length <= until
        ]

    def __len__(self) -> int:
        """How many minutes it holds."""
        return len(self._windows.keys() | self._traces.keys())
