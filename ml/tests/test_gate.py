"""Tests for the gate a new model has to pass (logad.gate, task 12.4, ADR 0105): how an exam
is marked, and who wins."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from logad.gate import Exam, Questions, Span, confirm, decide, examine

T0 = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def at(*minutes: int) -> set[datetime]:
    return {T0 + n * MINUTE for n in minutes}


def span(name: int, start: float, end: float) -> Span:
    return Span(name, T0 + start * MINUTE, T0 + end * MINUTE)


#: Faults 1 and 2 are asked about, 3 is only known. Minutes 0 to 29 are around the faults;
#: 40 to 99, without 90 and 91, are ordinary traffic.
QUESTIONS = Questions(
    length=MINUTE,
    spans=(span(1, 10.5, 12.5), span(2, 20.0, 22.0), span(3, 5.0, 5.5)),
    asked=frozenset({1, 2}),
    around=frozenset(at(*range(30))),
    ordinary=frozenset(at(*range(40, 90), *range(92, 100))),
)


def exam(alerted: Collection[datetime], verdict_ms: float = 0.1) -> Exam:
    return examine(QUESTIONS, alerted, verdict_ms)


# ---------------------------------------------------------------- the marks


def test_a_model_that_finds_every_fault_and_nothing_else_is_perfect() -> None:
    perfect = exam(at(11, 21))

    assert (perfect.recall, perfect.precision, perfect.f1) == (1.0, 1.0, 1.0)
    assert (perfect.false_alarms, perfect.false_alarms_per_hour) == (0, 0.0)
    assert perfect.hours == pytest.approx(58 / 60)


def test_faults_missed_and_false_minutes_cost_f1() -> None:
    # Fault 1 caught, fault 2 missed; three quiet minutes alerted.
    marked = exam(at(12, 0, 1, 29))

    assert marked.caught == (1,)
    assert (marked.recall, marked.precision) == (0.5, 0.25)
    assert marked.f1 == pytest.approx(2 * 0.5 * 0.25 / (0.5 + 0.25))


def test_a_minute_belongs_to_a_fault_from_its_start_to_its_end_included() -> None:
    assert [n for n in range(30) if exam(at(n)).caught] == [10, 11, 12, 20, 21, 22]
    # Minute 10 ends after the fault began; a fault's end is a moment of minute 22.
    assert exam(at(9, 19, 23)).false_around == 3


def test_a_fault_counts_once_however_often_it_alerted() -> None:
    assert exam(at(10, 11, 12, 20)).f1 == exam(at(12, 20)).f1 == 1.0


def test_an_alert_about_a_fault_that_is_not_asked_is_neither_right_nor_false() -> None:
    assert exam(at(5)) == exam(())


def test_minutes_outside_the_exam_do_not_count() -> None:
    assert exam(at(35, 90, 91, 200)) == exam(())


def test_false_alarms_are_counted_in_ordinary_traffic_only() -> None:
    marked = exam(at(0, 40, 41, 99))

    assert (marked.false_alarms, marked.false_around) == (3, 1)
    assert marked.false_alarms_per_hour == pytest.approx(3 / (58 / 60))


def test_a_model_that_never_alerts_or_always_does_is_a_bad_one() -> None:
    silent = exam(())
    assert (silent.recall, silent.precision, silent.f1) == (0.0, 0.0, 0.0)

    always = exam(at(*range(100)))
    assert always.recall == 1.0
    assert always.f1 < 0.2
    assert always.false_alarms_per_hour == 60.0


def test_an_exam_without_questions_marks_nothing() -> None:
    empty = replace(QUESTIONS, asked=frozenset(), around=frozenset(), ordinary=frozenset())
    marked = examine(empty, at(1, 11, 50), 0.1)
    assert (marked.recall, marked.precision, marked.f1) == (0.0, 0.0, 0.0)
    assert marked.false_alarms_per_hour == 0.0


def test_the_summary_says_it_all() -> None:
    assert exam(at(12, 0, 40), 0.12345).summary() == {
        "f1": 0.5,
        "recall": 0.5,
        "precision": 0.5,
        "faults": 2,
        "caught": [1],
        "false_around": 1,
        "false_alarms_per_hour": 1.0345,
        "false_alarms": 1,
        "hours": 0.97,
        "verdict_ms": 0.1235,
    }
    thirds = replace(exam(at(12, 0, 1)), faults=3).summary()
    assert (thirds["f1"], thirds["recall"], thirds["precision"]) == (0.3333, 0.3333, 0.3333)


# ---------------------------------------------------------------- who wins

CHAMPION = exam(at(11, 0, 40, 41))  # one fault of two, one false minute; two false alarms


@pytest.mark.parametrize(
    ("alerted", "why"),
    [
        (at(11, 21, 0, 40, 41), "a better F1, as many false alarms"),
        (at(11, 0, 40), "the same F1, fewer false alarms"),
        (at(11, 21), "better in both"),
    ],
)
def test_a_better_model_passes(alerted: set[datetime], why: str) -> None:
    decision = decide(CHAMPION, exam(alerted), 1.0)
    assert decision.passed, why
    assert decision.why.startswith("better than the champion (F1 ")


@pytest.mark.parametrize(
    ("alerted", "why"),
    [
        (at(11, 0, 1, 40), "finds the faults less well"),
        (at(0, 40), "finds the faults less well"),
        (at(11, 21, 40, 41, 42), "more false alarms"),
        (at(11, 0, 40, 41), "no better than the champion"),
        (at(12, 29, 50, 60), "no better than the champion"),  # other minutes, the same marks
    ],
)
def test_a_model_that_is_worse_in_one_thing_or_no_better_is_turned_down(
    alerted: set[datetime], why: str
) -> None:
    decision = decide(CHAMPION, exam(alerted), 1.0)
    assert not decision.passed
    assert decision.why.startswith(why)


def test_a_slow_model_is_turned_down_however_good_it_is() -> None:
    good = at(11, 21)
    assert decide(CHAMPION, exam(good, verdict_ms=1.0), 1.0).passed
    slow = decide(CHAMPION, exam(good, verdict_ms=1.3), 1.0)
    assert not slow.passed
    assert slow.why == "too slow (a verdict takes 1.30 ms, and may take 1 ms)"
    # The champion's own time is not held against the challenger.
    assert decide(replace(CHAMPION, verdict_ms=9.0), exam(good), 1.0).passed


def test_every_reason_is_given() -> None:
    worst = decide(CHAMPION, exam(at(0, 40, 41, 42), verdict_ms=2.0), 1.0)
    assert worst.why == (
        "finds the faults less well (F1 0.000, the champion's 0.500); more false alarms (3.10"
        " false alarms an hour, the champion's 2.07); too slow (a verdict takes 2.00 ms, and"
        " may take 1 ms)"
    )


minutes = st.sets(st.integers(0, 99)).map(lambda numbers: at(*numbers))


@given(minutes, minutes)
def test_two_models_never_beat_each_other(a: set[datetime], b: set[datetime]) -> None:
    first, second = exam(a), exam(b)
    assert not (decide(first, second, 1.0).passed and decide(second, first, 1.0).passed)
    assert not decide(first, first, 1.0).passed


@given(minutes, st.integers(0, 99))
def test_one_more_false_minute_never_helps(alerted: set[datetime], minute: int) -> None:
    [one] = at(minute)
    if QUESTIONS.about_a_fault(one):
        return
    assert not decide(exam(alerted), exam(alerted | {one}), 1.0).passed


@given(minutes)
def test_the_marks_are_shares_and_f1_is_their_harmonic_mean(alerted: set[datetime]) -> None:
    marked = exam(alerted)
    assert 0.0 <= marked.recall <= 1.0
    assert 0.0 <= marked.precision <= 1.0
    if marked.caught:
        mean = 2 / (1 / marked.recall + 1 / marked.precision)
        assert marked.f1 == pytest.approx(mean)
    else:
        assert marked.f1 == 0.0


# ---------------------------------------------------------------- after its trial


@pytest.mark.parametrize(
    ("alerted", "why"),
    [
        (at(11, 0, 40, 41), "the same marks"),
        (at(11, 21, 0, 40, 41), "a fault more"),
        (at(11, 0, 40), "a false alarm less"),
    ],
)
def test_a_challenger_that_is_not_worse_takes_over(alerted: set[datetime], why: str) -> None:
    decision = confirm(CHAMPION, exam(alerted), 1.0)
    assert decision.passed, why
    assert decision.why.startswith("as good as the champion (")


def test_a_challenger_that_is_worse_is_dropped() -> None:
    fewer = confirm(CHAMPION, exam(at(0, 40, 41)), 1.0)
    assert (fewer.passed, fewer.why) == (
        False, "finds the faults less well (0 of 2 faults caught, the champion's 1)"
    )  # fmt: skip
    more = confirm(CHAMPION, exam(at(11, 21, 0, 40, 41, 42)), 1.0)
    assert not more.passed
    assert more.why == "more false alarms (3.10 false alarms an hour, the champion's 2.07)"
    slow = confirm(CHAMPION, exam(at(11, 21), verdict_ms=1.01), 1.0)
    assert (slow.passed, slow.why[:8]) == (False, "too slow")


def test_a_trial_without_a_fault_is_decided_by_the_false_alarms() -> None:
    quiet = replace(QUESTIONS, asked=frozenset(), around=frozenset())
    champion, same, worse = (
        examine(quiet, at(*n), 0.1) for n in ((40, 41), (50, 51), (40, 41, 42))
    )

    decision = confirm(champion, same, 1.0)
    assert decision.passed
    assert "(no fault in that time; 2.07 false alarms an hour" in decision.why
    assert not confirm(champion, worse, 1.0).passed


@given(minutes, minutes)
def test_what_wins_the_exam_would_also_hold_in_the_trial(
    a: set[datetime], b: set[datetime]
) -> None:
    if decide(exam(a), exam(b), 1.0).passed:
        assert confirm(exam(a), exam(b), 1.0).passed
