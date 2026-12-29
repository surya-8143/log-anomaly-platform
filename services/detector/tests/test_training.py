"""What the core keeps of each minute for the training (ADR 0104), with stand-in models:
what is counted, in which minute, and when a minute is handed out. That it is what
``logad export`` says of the same lines is test_parity.py's."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from detector.detect import Detector
from detector.lines import Line
from detector.training import TrainingMinute, TrainingTraces, TrainingWindow
from detector_testing import MINUTE, ORDERS, PAYMENTS, SF, T0, line, models, request

S = timedelta(seconds=1)
MS = timedelta(milliseconds=1)
FIRST = T0 + MINUTE  # the first minute judged: T0's is the warm-up
STARTED = f"{SF} | info | checkout started"
CREATED = f"{ORDERS} | info | order created"
FAILED = f"{ORDERS} | error | database error"


def keeper(known: Iterable[str] = (SF, ORDERS)) -> Detector:
    """A detector that keeps the training's minutes, past its warm-up."""
    detector = Detector(models(keys={name: [] for name in known}), keep_training=True)
    detector.add(line(SF, "cart created", at=T0))
    return detector


def kept(detector: Detector, *lines: Line, until: datetime) -> list[TrainingMinute]:
    """What it hands out for `lines` once a line of `until` has come."""
    for one in [*lines, line(SF, "cart created", at=until)]:
        detector.add(one)
    return detector.take_training()


def checkout(at: datetime, trace_id: str, last: str = "order created") -> list[Line]:
    severity = "error" if last == "database error" else "info"
    return [
        line(SF, "checkout started", at=at, trace_id=trace_id),
        line(ORDERS, last, at=at + 10 * MS, trace_id=trace_id, severity=severity),
    ]


def test_a_minute_has_every_services_lines_counted() -> None:
    """Of a service the model does not know too, and a silent one that it does."""
    page: dict[str, Any] = {"method": "GET", "route": "/products"}
    [minute] = kept(
        keeper([SF, ORDERS]),
        request(SF, status=200, at=FIRST, duration_ms=10.0, **page),
        request(SF, status=200, at=FIRST + S, duration_ms=30.0, **page),
        request(SF, status=503, at=FIRST + 2 * S, duration_ms=20.0, **page),
        line(SF, "stock is low", at=FIRST + 3 * S, severity="warn"),
        line(SF, "stock is low", at=FIRST + 5 * S, severity="warn"),
        line("shop-search", "index built", at=FIRST + 4 * S),
        until=FIRST + 2 * MINUTE,
    )

    silent: dict[str, Any] = {
        "lines": 0,
        "errors": 0,
        "warnings": 0,
        "requests": 0,
        "server_errors": 0,
    }
    unknown: dict[str, Any] = {
        "duration_p50_ms": None,
        "duration_p95_ms": None,
        "duration_max_ms": None,
    }
    span: dict[str, Any] = {"start": FIRST, "end": FIRST + MINUTE}
    done = f"{SF} | info | request completed | GET /products 200"
    broken = f"{SF} | error | request completed | GET /products 503"
    assert minute == TrainingMinute(
        FIRST,
        (
            TrainingWindow(service=ORDERS, keys={}, **span, **silent, **unknown),
            TrainingWindow(
                service="shop-search",
                keys={"shop-search | info | index built": 1},
                **span,
                **{**silent, "lines": 1},
                **unknown,
            ),
            TrainingWindow(
                service=SF,
                keys={done: 2, broken: 1, f"{SF} | warn | stock is low": 2},
                **span,
                lines=5,
                errors=1,
                warnings=2,
                requests=3,
                server_errors=1,
                duration_p50_ms=20.0,
                duration_p95_ms=29.0,
                duration_max_ms=30.0,
            ),
        ),
        (),
    )


def test_traces_are_counted_by_pattern_the_most_common_first() -> None:
    [minute] = kept(
        keeper(),
        *checkout(FIRST, "a", "database error"),
        *checkout(FIRST + S, "b"),
        *checkout(FIRST + 2 * S, "c"),
        until=FIRST + 2 * MINUTE,
    )

    assert minute.traces == (
        TrainingTraces(FIRST, (CREATED, STARTED), traces=2, errors=0),  # sorted
        TrainingTraces(FIRST, (FAILED, STARTED), traces=1, errors=1),
    )


def test_a_trace_belongs_to_the_minute_of_its_last_line() -> None:
    across = checkout(FIRST + MINUTE - 5 * MS, "a")

    first, second = kept(keeper(), *across, until=FIRST + 3 * MINUTE)

    assert (first.start, first.traces) == (FIRST, ())
    assert (second.start, [t.traces for t in second.traces]) == (FIRST + MINUTE, [1])


def test_a_minute_is_handed_out_once_and_only_when_its_traces_are_judged_too() -> None:
    """Its window closes 15 s (the lateness) after its end, its last traces 5 s later."""
    detector = keeper()
    end = FIRST + MINUTE

    assert kept(detector, *checkout(end - S, "a"), until=end + 15 * S) == []
    assert detector.stats.windows_scored == 2
    assert kept(detector, until=end + 20 * S - MS) == []
    assert detector.held().training == 1
    [minute] = kept(detector, until=end + 20 * S)
    assert [t.traces for t in minute.traces] == [1]

    assert detector.take_training() == []
    assert detector.held().training == 0


def test_minutes_come_in_order_and_one_without_a_line_is_not_there() -> None:
    minutes = kept(
        keeper(),
        line(SF, "cart created", at=FIRST),
        line(SF, "cart created", at=FIRST + 3 * MINUTE),
        until=FIRST + 9 * MINUTE,
    )

    assert [minute.start for minute in minutes] == [FIRST, FIRST + 3 * MINUTE]


def test_the_warm_up_is_not_kept() -> None:
    """Its minute, and the traces with a line in it."""
    [minute] = kept(
        keeper(), *checkout(FIRST - 5 * MS, "a"), *checkout(FIRST, "b"), until=FIRST + 2 * MINUTE
    )

    assert minute.start == FIRST
    assert [t.traces for t in minute.traces] == [1]


def test_a_trace_that_came_too_late_is_left_out() -> None:
    """It is judged by its first line, as the second is not there yet: half a pattern, which
    a model would learn as a whole one."""
    detector = keeper()
    assert len(kept(detector, line(SF, "x", at=FIRST), until=FIRST + 2 * MINUTE)) == 1

    after = kept(detector, *checkout(FIRST + S, "a"), until=FIRST + 4 * MINUTE)

    assert detector.stats.traces_checked == 1
    assert [(minute.start, minute.traces) for minute in after] == [(FIRST + 2 * MINUTE, ())]


def test_a_detector_that_is_not_asked_keeps_nothing() -> None:
    detector = Detector(models())
    detector.add(line(SF, "cart created", at=T0))

    assert kept(detector, *checkout(FIRST, "a"), until=FIRST + 5 * MINUTE) == []
    assert detector.held().training == 0


def test_a_model_of_other_services_keeps_the_same_minutes() -> None:
    """What is kept says what was written, not what a model made of it."""
    lines = [*checkout(FIRST, "a"), line(PAYMENTS, "payment authorized", at=FIRST)]

    [one] = kept(keeper([SF]), *lines, until=FIRST + 2 * MINUTE)
    [other] = kept(keeper([SF, ORDERS, PAYMENTS]), *lines, until=FIRST + 2 * MINUTE)

    assert one == other
