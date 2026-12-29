"""Whether a newly trained model may replace the one that runs (task 12.3, ADR 0105).

The **challenger** (the new model) and the **champion** (the one that runs) judge the same
minutes, which the challenger was not trained on. This module turns what each one found
into an :class:`Exam`, and compares the two in :func:`decide`. It reads and trains nothing:
``logad.retrain`` does.

**The exam has two parts:**

- **The faults** chaos made, each with the quiet minutes before it. A fault is **caught** if
  a minute that alerted meets its span, the rule of ``logad chaos-eval`` (ADR 0043). Every
  quiet minute that alerted is **false**. **F1** weighs the three: the faults caught, the
  faults missed and the false minutes.
- **Ordinary traffic:** the newest minutes that meet no fault's span. Every minute that
  alerted there is a false alarm. The minutes of incidents count too: each alert of the
  champion opened one, so without them the champion would never have a false alarm.

False alarms are counted in minutes, not as incidents: a model that alerts all the time
would have one long incident, which meets every fault, and so look perfect. And a fault
counts once, however many of its minutes alerted: a model is not better for repeating it.

**The challenger passes** when it is as good as the champion in both parts, better in one of
them, and within the time a verdict may take. A better F1 alone could not be asked for: a
champion that catches every fault, and nothing else, could never be replaced.

**After its trial** (:func:`confirm`, ADR 0106) the challenger has judged the same live minutes
as the champion for a day. It proved to be better in the exam already, so now it only must not
be worse: a day may well have no fault, and no minute that tells the two apart.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class Span:
    """When a fault could be noticed: from its start until some time after its end."""

    id: int
    start: datetime
    end: datetime  # included, as in the labels of the data (ADR 0032)

    def meets(self, minute: datetime, length: timedelta) -> bool:
        return minute <= self.end and minute + length > self.start


@dataclass(frozen=True)
class Exam:
    """What one model made of the minutes that both judged."""

    faults: int
    caught: tuple[int, ...]  # the IDs of the faults it noticed
    false_around: int  # quiet minutes around the faults that alerted
    false_alarms: int  # minutes of ordinary traffic that alerted
    hours: float  # of ordinary traffic
    verdict_ms: float  # how long a verdict takes (95th percentile)

    @property
    def recall(self) -> float:
        return len(self.caught) / self.faults if self.faults else 0.0

    @property
    def precision(self) -> float:
        found = len(self.caught) + self.false_around
        return len(self.caught) / found if found else 0.0

    @property
    def f1(self) -> float:
        caught = len(self.caught)
        wrong = self.faults - caught + self.false_around  # missed, or false
        return 2 * caught / (2 * caught + wrong) if caught else 0.0

    @property
    def false_alarms_per_hour(self) -> float:
        return self.false_alarms / self.hours if self.hours else 0.0

    def summary(self) -> dict[str, Any]:
        return {
            "f1": round(self.f1, 4),
            "recall": round(self.recall, 4),
            "precision": round(self.precision, 4),
            "faults": self.faults,
            "caught": list(self.caught),
            "false_around": self.false_around,
            "false_alarms_per_hour": round(self.false_alarms_per_hour, 4),
            "false_alarms": self.false_alarms,
            "hours": round(self.hours, 2),
            "verdict_ms": round(self.verdict_ms, 4),
        }


@dataclass(frozen=True)
class Questions:
    """The exam's minutes: the same for both models."""

    length: timedelta  # of a minute
    spans: tuple[Span, ...]  # every fault known, so an alert about another is not false
    asked: frozenset[int]  # the faults of the exam
    around: frozenset[datetime]  # their minutes, and the quiet ones before them
    ordinary: frozenset[datetime]  # the newest minutes; none of them meets a fault

    def about_a_fault(self, minute: datetime) -> bool:
        return any(span.meets(minute, self.length) for span in self.spans)


@dataclass(frozen=True)
class Decision:
    passed: bool
    why: str  # one sentence, for people


def examine(questions: Questions, alerted: Collection[datetime], verdict_ms: float) -> Exam:
    """The exam of a model that alerted in the minutes `alerted`."""
    near = [minute for minute in alerted if minute in questions.around]
    caught = (
        span.id
        for span in questions.spans
        if span.id in questions.asked and any(span.meets(m, questions.length) for m in near)
    )
    return Exam(
        faults=len(questions.asked),
        caught=tuple(sorted(caught)),
        false_around=sum(not questions.about_a_fault(minute) for minute in near),
        false_alarms=sum(minute in questions.ordinary for minute in alerted),
        hours=len(questions.ordinary) * questions.length / timedelta(hours=1),
        verdict_ms=verdict_ms,
    )


def _found(champion: Exam, challenger: Exam) -> str:
    return f"F1 {challenger.f1:.3f}, the champion's {champion.f1:.3f}"


def _caught(champion: Exam, challenger: Exam) -> str:
    if not champion.faults:
        return "no fault in that time"
    return (
        f"{len(challenger.caught)} of {champion.faults} faults caught,"
        f" the champion's {len(champion.caught)}"
    )


def _false(champion: Exam, challenger: Exam) -> str:
    return (
        f"{challenger.false_alarms_per_hour:.2f} false alarms an hour,"
        f" the champion's {champion.false_alarms_per_hour:.2f}"
    )


def _against(champion: Exam, challenger: Exam, budget_ms: float, found: str) -> list[str]:
    """What speaks against the challenger. Its verdicts may take `budget_ms`; the champion's
    are not held against it, as it runs already."""
    against = []
    if challenger.f1 < champion.f1:
        against.append(f"finds the faults less well ({found})")
    if challenger.false_alarms_per_hour > champion.false_alarms_per_hour:
        against.append(f"more false alarms ({_false(champion, challenger)})")
    if challenger.verdict_ms > budget_ms:
        against.append(
            f"too slow (a verdict takes {challenger.verdict_ms:.2f} ms, and may take"
            f" {budget_ms:g} ms)"
        )
    return against


def decide(champion: Exam, challenger: Exam, budget_ms: float) -> Decision:
    """After the exam: whether the challenger may go on, and why (or why not)."""
    found, false = _found(champion, challenger), _false(champion, challenger)
    against = _against(champion, challenger, budget_ms, found)
    if against:
        return Decision(False, "; ".join(against))
    if (challenger.f1, challenger.false_alarms_per_hour) == (
        champion.f1,
        champion.false_alarms_per_hour,
    ):
        return Decision(False, f"no better than the champion ({found}; {false})")
    return Decision(True, f"better than the champion ({found}; {false})")


def confirm(champion: Exam, challenger: Exam, budget_ms: float) -> Decision:
    """After its trial: whether the challenger becomes the champion, and why (or why not)."""
    caught = _caught(champion, challenger)
    against = _against(champion, challenger, budget_ms, caught)
    if against:
        return Decision(False, "; ".join(against))
    return Decision(True, f"as good as the champion ({caught}; {_false(champion, challenger)})")
