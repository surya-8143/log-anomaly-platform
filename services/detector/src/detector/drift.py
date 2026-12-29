"""Drift: is the shop moving away from what the window model learned (ADR 0103)?

A model is trained once, and the shop goes on changing: a new version writes other lines,
a database gets slower. The model then judges by a normal that is no more, and nothing
says so, except that its false alarms slowly rise. Two numbers per service say it sooner,
each from 0 (as in training) to 1 (nothing in common):

- **The mix of its lines:** the share that each key has of the service's lines, over the
  last `LINES_OVER`, against its training minutes'. All keys that training did not know
  count as one more.
- **Its scores:** those of the last `SCORES_OVER`, against the scores of the held-out
  normal minutes. Those are cut into ten parts of as many minutes each
  (``logad.shop_windows.normal_of``): does each part still get a tenth?

Both are the **Jensen-Shannon divergence** (`divergence`). Unlike the more usual ones it
has a highest value, and a key may be missing on either side.

**Why two:** another mix does not have to raise the scores, and slower answers change no
line. **Why not over the same time:** a minute has many lines but only one score, and a few
scores differ from any others by chance.

Every scored minute counts, alerting or not: the detector does not know what was a fault.
So an outage moves both numbers for a while, and the alerts on them wait for longer than
one lasts (observability/prometheus/alerts.yml).

There is no number until the time is full. After a restart both are read back from
platform-db (the lines as they are kept for the training, ADR 0104), so there is no waiting.
After a longer pause, such as the laptop's night, the hour is made of minutes from before
and after it for a while: the alert on the lines waits for longer than that. A new model
starts with no scores, as it scores the same minute differently. The lines stay: they are
the shop's.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from detector.detect import WindowScore
from detector.models import Models, Normal, WindowModel

LINES_OVER = timedelta(hours=1)  # a whole day of the demo shop (ADR 0019): its nights differ
SCORES_OVER = timedelta(hours=6)


@dataclass(frozen=True)
class Scored:
    """A minute scored before this start, as platform-db has it."""

    service: str
    start: datetime
    score: float
    threshold: float
    model_version: int | None


@dataclass(frozen=True)
class Written:
    """What a service wrote in a minute before this start, as platform-db has it."""

    service: str
    start: datetime
    lines: Mapping[str, int]  # how many of each key


@dataclass(frozen=True)
class Drift:
    """How far a service is from its model's training, 0 to 1; None: not known (yet)."""

    lines: float | None = None
    scores: float | None = None


@dataclass
class _Recent:
    """A service's last minutes, as many as count."""

    lines: deque[Mapping[str, int]]
    scores: deque[float]
    latest: datetime | None = None


class DriftWatch:
    """Give it every scored minute with :meth:`add`; :meth:`now` says how things are."""

    def __init__(
        self, models: Models, last: Iterable[Scored] = (), wrote: Iterable[Written] = ()
    ) -> None:
        """`last` and `wrote`: the minutes before this start, the latest first. Of the scores
        those count that this version gave since it took over; of the lines, all."""
        self._model = models.windows
        self._recent = {service: self._nothing() for service in models.windows.services}
        another = set[str]()  # services whose minute before was another version's
        for minute in last:
            model = models.windows.services.get(minute.service)
            this = model and (models.window_version, model.threshold)
            if (minute.model_version, minute.threshold) != this:
                another.add(minute.service)
            if minute.service in another:
                continue
            recent = self._recent[minute.service]
            recent.latest = recent.latest or minute.start
            if not _full(recent.scores):
                recent.scores.appendleft(minute.score)
        for written in wrote:
            if (known := self._recent.get(written.service)) is None:
                continue  # a service the model does not know
            known.latest = max(known.latest or written.start, written.start)
            if not _full(known.lines):
                known.lines.appendleft(written.lines)

    def _nothing(self) -> _Recent:
        minute = self._model.window
        return _Recent(deque(maxlen=LINES_OVER // minute), deque(maxlen=SCORES_OVER // minute))

    def add(self, model: WindowModel, scores: Iterable[WindowScore]) -> None:
        """`scores`: minutes that `model` just scored."""
        if model is not self._model:
            self._model = model
            before = self._recent
            self._recent = {service: self._nothing() for service in model.services}
            for service in before.keys() & self._recent.keys():
                self._recent[service].lines = before[service].lines
                self._recent[service].latest = before[service].latest
        for window in scores:
            recent = self._recent[window.service]
            if recent.latest is not None and window.start <= recent.latest:
                continue  # judged once more after a crash
            recent.latest = window.start
            recent.lines.append(window.counts)
            recent.scores.append(window.score)

    def now(self) -> dict[str, Drift]:
        """Every service of the model."""
        return {
            service: _drift(model.normal, self._recent[service])
            for service, model in self._model.services.items()
        }


def _drift(normal: Normal | None, recent: _Recent) -> Drift:
    if normal is None:
        return Drift()
    return Drift(
        lines=_lines(normal, recent.lines) if _full(recent.lines) else None,
        scores=_scores(normal, recent.scores) if _full(recent.scores) else None,
    )


def _full(minutes: deque[Mapping[str, int]] | deque[float]) -> bool:
    return len(minutes) == minutes.maxlen


def _lines(normal: Normal, minutes: Iterable[Mapping[str, int]]) -> float | None:
    lines: Counter[str] = Counter()
    for minute in minutes:
        lines.update(minute)
    if not lines:
        return None  # an hour of silence has no mix
    known = [lines[key] for key in normal.lines]
    return divergence([*normal.lines.values(), 0], [*known, lines.total() - sum(known)])


def _scores(normal: Normal, scores: Iterable[float]) -> float:
    parts = Counter(bisect_right(normal.score_edges, score) for score in scores)
    return divergence(normal.score_minutes, [parts[i] for i in range(len(normal.score_minutes))])


def divergence(normal: Sequence[int], now: Sequence[int]) -> float:
    """The Jensen-Shannon divergence of two counts of the same things, in bits: 0 if each
    thing has the same share in both, 1 if nothing is in both. In between, a kind of line
    never seen that is 2 % of all lines gives about 0.01."""
    p, q = (np.asarray(counts, dtype=np.float64) / sum(counts) for counts in (normal, now))
    middle = (p + q) / 2

    def apart(shares: np.ndarray[tuple[int], np.dtype[np.float64]]) -> float:
        some = shares > 0
        return float(np.sum(shares[some] * np.log2(shares[some] / middle[some])))

    return min(max((apart(p) + apart(q)) / 2, 0.0), 1.0)  # rounding may leave the scale
