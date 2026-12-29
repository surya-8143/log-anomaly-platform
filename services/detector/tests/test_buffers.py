"""What the detector holds while it runs, and when it lets go (ADR 0035).

It buffers each window (a service and whole minute) until the watermark passes the
window's end, and each trace until no line of it has come for `trace_idle`. It remembers
a judged trace's ID for `remember_traces`, so a late line of it is not taken for a new
trace. Each is let go once final: hours of traffic must leave as much in memory as one
hour does, and every line must end up counted once, in a verdict or as left out.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from detector.detect import ONE_SOURCE, Detector, Finding, Held, TraceAnomaly, WindowScore
from detector.lines import Line
from detector.training import TrainingMinute
from detector_testing import MINUTE, ORDERS, PAYMENTS, SERVICES, SF, T0, line, models

S = timedelta(seconds=1)
MS = timedelta(milliseconds=1)
HOUR = timedelta(hours=1)
EVERY = 2 * S  # a checkout every 2 s: about the shop's busiest hour


def feed(detector: Detector, lines: Iterable[Line]) -> list[Finding]:
    return [finding for added in lines for finding in detector.add(added)]


def windows(findings: Iterable[Finding]) -> list[WindowScore]:
    return [f for f in findings if isinstance(f, WindowScore)]


def traces(findings: Iterable[Finding]) -> list[TraceAnomaly]:
    return [f for f in findings if isinstance(f, TraceAnomaly)]


def tick(at: datetime) -> Line:
    """A line with no trace, to move the detector's time on."""
    return line(PAYMENTS, "tick", at=at)


def checkout(at: datetime, trace_id: str) -> list[Line]:
    return [
        line(SF, "checkout started", at=at, trace_id=trace_id),
        line(ORDERS, "order created", at=at + 3 * MS, trace_id=trace_id),
        line(PAYMENTS, "payment approved", at=at + 6 * MS, trace_id=trace_id),
    ]


def steady(start: datetime, end: datetime) -> Iterator[Line]:
    """A checkout every `EVERY`, and a line with no trace in between, from start to end."""
    at, n = start, 0
    while at < end:
        yield from checkout(at, f"{start:%H}-{n}")
        yield line(SF, "cache refreshed", at=at + S)
        at, n = at + EVERY, n + 1


# ---------------------------------------------------------------- over hours


def test_hours_of_traffic_leave_as_much_held_as_the_first_hour() -> None:
    # It knows no pattern: every checkout is an anomaly.
    detector = Detector(models(), keep_training=True)
    found: list[Finding] = []
    held: list[Held] = []
    kept: list[TrainingMinute] = []
    for hour in range(3):
        found += feed(detector, steady(T0 + hour * HOUR, T0 + (hour + 1) * HOUR))
        kept += detector.take_training()
        held.append(detector.held())

    assert held[0] == held[1] == held[2]  # not growing
    now, defaults = held[2], detector.settings
    span = defaults.lateness + defaults.trace_idle  # how far an open trace's end can lag
    assert now.windows <= 2  # the minute the watermark is in, and the latest line's
    assert now.window_lines <= ((MINUTE + defaults.lateness) // EVERY + 1) * 4  # 4 lines each
    assert now.traces <= span // EVERY + 1
    assert now.trace_lines == 3 * now.traces
    assert now.remembered <= defaults.remember_traces // EVERY + 1
    assert now.waiting == 0
    assert now.training <= 2  # the minutes that are not final yet
    assert [m.start for m in kept] == [T0 + n * MINUTE for n in range(1, 3 * 60 - 1)]
    # One queue entry each: no stale ones pile up (no ID comes back, none is skipped).
    assert now.queued == now.traces + now.remembered
    # Nothing was lost on the way: each line is in a scored window or still held.
    scored = sum(w.lines for w in windows(found))
    stats = detector.stats
    assert stats.lines == stats.warmup_lines + scored + now.window_lines
    assert stats.late_lines == stats.late_trace_lines == stats.duplicates == 0
    assert (
        len(traces(found)) == stats.traces_checked == 3 * 1800 - stats.traces_skipped - now.traces
    )


@settings(max_examples=200, deadline=None)
@given(st.data())
def test_every_line_is_counted_once_and_nothing_is_held_once_all_is_final(
    data: st.DataObject,
) -> None:
    """Lines at any times over 5 minutes, some in traces, some sent twice, arriving up to
    40 s out of order (so some come after their window closed): each is counted in
    exactly one place, and once the time is past everything, nothing is held."""
    sent: list[tuple[int, Line]] = []
    for offset in data.draw(st.lists(st.integers(0, 5 * 60_000), min_size=1, max_size=60)):
        trace_id = data.draw(st.sampled_from([None, None, "a", "b", "c"]))
        added = line(
            data.draw(st.sampled_from(SERVICES)),
            data.draw(st.sampled_from(["checkout started", "order created", "tick"])),
            at=T0 + offset * MS,
            trace_id=trace_id,
        )
        arrives = offset + data.draw(st.integers(0, 40_000))  # how late, in ms
        sent.append((arrives, added))
        if trace_id is None and data.draw(st.booleans()):
            sent.append((arrives, added))  # delivered twice (Kafka is at least once)
    order = [added for _, added in sorted(sent, key=lambda pair: pair[0])]

    detector = Detector(models())
    found = feed(detector, order)
    found += detector.progress(ONE_SOURCE, T0 + 2 * HOUR)  # past everything, no new line

    stats = detector.stats
    scored = sum(w.lines for w in windows(found))
    assert stats.lines == len(order)
    assert stats.lines == stats.warmup_lines + stats.late_lines + stats.duplicates + scored
    assert detector.held() == Held(0, 0, 0, 0, 0, 0, 0)


# ---------------------------------------------------------------- at the edges


def test_a_trace_is_judged_the_moment_it_has_been_idle_for_trace_idle() -> None:
    detector = Detector(models())
    last = T0 + 70 * S + 6 * MS
    feed(detector, [line(at=T0), *checkout(T0 + 70 * S, "t")])
    # Judged once the watermark (latest line - 15 s) reaches its last line + 5 s.
    just_before = last + detector.settings.lateness + detector.settings.trace_idle - MS / 1000

    assert traces(feed(detector, [tick(just_before)])) == []
    (anomaly,) = traces(feed(detector, [tick(just_before + MS / 1000)]))

    assert (anomaly.trace_id, anomaly.end) == ("t", last)
    assert detector.held().traces == 0


def test_a_trace_across_a_minute_boundary_is_one_trace_with_each_line_in_its_minute() -> None:
    detector = Detector(models())
    feed(detector, [line(at=T0)])  # the warm-up minute
    crossing = [
        line(SF, "checkout started", at=T0 + 2 * MINUTE - 2 * MS, trace_id="x"),
        line(ORDERS, "order created", at=T0 + 2 * MINUTE + 4 * MS, trace_id="x"),
    ]

    found = feed(detector, [*crossing, tick(T0 + 4 * MINUTE)])

    (anomaly,) = traces(found)  # judged once, both lines in it
    assert anomaly.keys == (
        "shop-storefront | info | checkout started",
        "shop-orders | info | order created",
    )
    assert (anomaly.start, anomaly.end) == (crossing[0].time, crossing[1].time)
    lines_in = {(w.service, w.start): w.lines for w in windows(found)}
    assert lines_in[SF, T0 + MINUTE] == 1  # the storefront's line in minute 1
    assert lines_in[ORDERS, T0 + 2 * MINUTE] == 1  # the order's in minute 2
    assert lines_in[SF, T0 + 2 * MINUTE] == lines_in[ORDERS, T0 + MINUTE] == 0


def test_a_line_too_late_for_its_minute_still_joins_its_trace_while_it_is_open() -> None:
    detector = Detector(models())
    feed(detector, [line(at=T0), line(SF, "checkout started", at=T0 + 119 * S, trace_id="t")])
    feed(detector, [tick(T0 + 2 * MINUTE + 15 * S)])  # minute 1 closes; "t" idle until 124 s

    late = line(ORDERS, "order created", at=T0 + 119 * S + 500 * MS, trace_id="t")
    found = feed(detector, [late, tick(T0 + 3 * MINUTE)])

    assert detector.stats.late_lines == 1  # minute 1 was scored without it
    (anomaly,) = traces(found)
    assert anomaly.keys == (
        "shop-storefront | info | checkout started",
        "shop-orders | info | order created",
    )
    assert detector.stats.late_trace_lines == 0
