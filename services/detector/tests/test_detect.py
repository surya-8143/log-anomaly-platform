"""The detector's core with stand-in models: when windows and traces become final, what
is left out, and that the order lines arrive in does not change the verdicts.

The stand-in window model scores a row as the sum of its features (`SumSession`); the
stand-in trace model knows the patterns a test gives it.
"""

from __future__ import annotations

import random
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from detector.detect import (
    Detector,
    DetectorSettings,
    Finding,
    TraceAnomaly,
    UnknownSourceError,
    WindowLengthChangedError,
    WindowScore,
)
from detector.lines import Line
from detector_testing import (
    MINUTE,
    ORDERS,
    PAYMENTS,
    SERVICES,
    SF,
    T0,
    line,
    lines_of,
    models,
    request,
    shop_rows,
)

S = timedelta(seconds=1)
CHECKOUT = ["shop-storefront | info | checkout started", "shop-orders | info | order created"]


def feed(detector: Detector, lines: Iterable[Line]) -> list[Finding]:
    return [finding for added in lines for finding in detector.add(added)]


def windows(findings: Iterable[Finding]) -> list[WindowScore]:
    return [f for f in findings if isinstance(f, WindowScore)]


def traces(findings: Iterable[Finding]) -> list[TraceAnomaly]:
    return [f for f in findings if isinstance(f, TraceAnomaly)]


def tick(at: datetime) -> Line:
    """A line with no trace, to move the detector's time on."""
    return line(PAYMENTS, "tick", at=at)


def feed_from(detector: Detector, source: str, lines: Iterable[Line]) -> list[Finding]:
    return [finding for added in lines for finding in detector.add(added, source)]


# ---------------------------------------------------------------- settings


def test_settings_must_make_sense() -> None:
    with pytest.raises(ValueError, match="lateness"):
        DetectorSettings(lateness=-S)
    with pytest.raises(ValueError, match="trace_idle"):
        DetectorSettings(trace_idle=timedelta(0))
    with pytest.raises(ValueError, match="remember_traces"):
        DetectorSettings(remember_traces=10 * S)


# ---------------------------------------------------------------- windows


def test_the_first_window_is_warm_up_and_is_never_scored() -> None:
    detector = Detector(models())

    found = feed(detector, [line(at=T0 + 10 * S), line(at=T0 + 50 * S), tick(T0 + 3 * MINUTE)])

    assert detector.scoring_from == T0 + MINUTE
    assert detector.stats.warmup_lines == 2
    assert all(w.start >= T0 + MINUTE for w in windows(found))


def test_a_window_closes_once_the_watermark_reaches_its_end() -> None:
    detector = Detector(models())
    feed(detector, [line(at=T0 + 10 * S), line(SF, "hello", at=T0 + 65 * S)])

    assert feed(detector, [line(ORDERS, "x", at=T0 + 2 * MINUTE + 14 * S)]) == []
    assert detector.watermark == T0 + MINUTE + 59 * S
    found = feed(detector, [line(ORDERS, "x", at=T0 + 2 * MINUTE + 15 * S)])

    assert [(w.service, w.start, w.end, w.lines) for w in windows(found)] == [
        (ORDERS, T0 + MINUTE, T0 + 2 * MINUTE, 0),  # silent services are scored too
        (PAYMENTS, T0 + MINUTE, T0 + 2 * MINUTE, 0),
        (SF, T0 + MINUTE, T0 + 2 * MINUTE, 1),
    ]
    assert detector.stats.windows_scored == 3


def test_a_window_is_scored_by_its_services_model_and_alerts_at_its_threshold() -> None:
    keys: dict[str, list[str]] = {s: [] for s in SERVICES}
    keys[SF] = ["shop-storefront | info | request completed | GET /products 200"]
    detector = Detector(models(keys=keys, threshold=13.0))
    feed(detector, [line(at=T0)])

    found = feed(
        detector,
        [
            request(SF, "GET", "/products", 200, at=T0 + 61 * S, duration_ms=4.0),
            request(SF, "GET", "/products", 503, at=T0 + 62 * S, duration_ms=2.0),
            line(SF, "boom", at=T0 + 63 * S, severity="error"),
            tick(T0 + 2 * MINUTE + 15 * S),
        ],
    )
    (score,) = (w for w in windows(found) if w.service == SF)

    # key=GET 200: 1, unseen: 2, lines: 3, errors: 2, warnings: 0, requests: 2,
    # server_errors: 1, p50: 3, p95: 3.9, max: 4
    assert score.score == pytest.approx(1 + 2 + 3 + 2 + 2 + 1 + 3 + 3.9 + 4)
    assert score.threshold == 13.0
    assert score.alert
    assert (score.lines, score.errors) == (3, 2)
    assert score.unseen == (
        ("shop-storefront | error | boom", 1),
        ("shop-storefront | error | request completed | GET /products 503", 1),
    )
    assert score.model_version == 2
    assert not replace(score, score=12.99).alert
    assert replace(score, score=13.0).alert  # score >= threshold


def test_a_window_names_its_three_most_common_unseen_keys() -> None:
    detector = Detector(models())
    feed(detector, [line(at=T0)])
    written = ["a"] * 1 + ["c"] * 2 + ["b"] * 3 + ["d"] * 3  # by count, then by name
    found = feed(detector, [line(SF, t, at=T0 + 61 * S) for t in written])
    found += feed(detector, [tick(T0 + 2 * MINUTE + 15 * S)])
    (score,) = (w for w in windows(found) if w.service == SF)

    assert score.unseen == (
        ("shop-storefront | info | b", 3),
        ("shop-storefront | info | d", 3),
        ("shop-storefront | info | c", 2),
    )


def test_a_window_counts_its_lines_by_key() -> None:
    detector = Detector(models(keys={ORDERS: [f"{ORDERS} | info | order paid"], SF: []}))
    detector.add(line(at=T0))
    paid = [line(ORDERS, "order paid", at=T0 + MINUTE + i * S) for i in range(3)]
    failed = line(ORDERS, "database error", severity="error", at=T0 + MINUTE)

    found = [f for one in [*paid, failed, line(at=T0 + 3 * MINUTE)] for f in detector.add(one)]

    assert [(f.service, f.counts) for f in found if isinstance(f, WindowScore)] == [
        (ORDERS, {f"{ORDERS} | info | order paid": 3, f"{ORDERS} | error | database error": 1}),
        (SF, {}),
    ]


def test_a_minute_with_no_line_at_all_is_not_scored() -> None:
    detector = Detector(models())
    found = feed(
        detector,
        [
            line(at=T0),
            line(at=T0 + 70 * S),
            # minute 2: nothing (the pipeline was down)
            line(at=T0 + 3 * MINUTE + 10 * S),
            tick(T0 + 5 * MINUTE + 15 * S),  # minute 4 closes: nothing in it either
        ],
    )

    assert sorted({w.start for w in windows(found)}) == [T0 + MINUTE, T0 + 3 * MINUTE]
    assert detector.stats.windows_silent == 2  # minutes 2 and 4
    assert detector.stats.windows_scored == 2 * len(SERVICES)


def test_a_line_within_the_lateness_counts_and_a_later_one_does_not() -> None:
    detector = Detector(models())
    feed(detector, [line(at=T0), line(at=T0 + 61 * S), line(at=T0 + 2 * MINUTE + 14 * S)])
    feed(detector, [line(SF, "on time", at=T0 + 119 * S)])  # 15 s behind the latest: in time
    feed(detector, [tick(T0 + 2 * MINUTE + 15 * S)])  # minute 1 closes
    found = feed(detector, [line(SF, "too late", at=T0 + 100 * S)])

    assert found == []
    assert detector.stats.late_lines == 1
    closed = feed(detector, [tick(T0 + 4 * MINUTE)])
    assert {w.start for w in windows(closed)} == {T0 + 2 * MINUTE}


def test_a_line_seen_twice_counts_once() -> None:
    detector = Detector(models())
    twice = line(SF, "hello", at=T0 + 61 * S, trace_id="t1")
    found = feed(detector, [line(at=T0), twice, twice, tick(T0 + 2 * MINUTE + 15 * S)])
    (score,) = (w for w in windows(found) if w.service == SF)

    assert score.lines == 1
    assert detector.stats.duplicates == 1
    assert detector.stats.lines == 4


# ---------------------------------------------------------------- traces


def checkout(at: datetime, trace_id: str, *extra: str) -> list[Line]:
    lines = [
        line(SF, "checkout started", at=at, trace_id=trace_id),
        line(ORDERS, "order created", at=at + timedelta(milliseconds=3), trace_id=trace_id),
    ]
    later = at + timedelta(milliseconds=9)
    return lines + [line(ORDERS, t, at=later, severity="error", trace_id=trace_id) for t in extra]


def test_a_trace_is_judged_once_it_has_been_idle_long_enough() -> None:
    detector = Detector(models(patterns=[CHECKOUT]))
    feed(
        detector,
        [line(at=T0), *checkout(T0 + 70 * S, "known"), *checkout(T0 + 70 * S, "new", "db error")],
    )

    assert feed(detector, [tick(T0 + 90 * S)]) == []  # watermark 75 s: 0.009 s too early
    found = traces(feed(detector, [tick(T0 + 91 * S)]))

    assert [t.trace_id for t in found] == ["new"]
    (anomaly,) = found
    assert anomaly.keys == (*CHECKOUT, "shop-orders | error | db error")  # in time order
    assert anomaly.new_keys == ("shop-orders | error | db error",)
    assert anomaly.services == (SF, ORDERS)
    assert anomaly.errors == 1
    assert (anomaly.start, anomaly.end) == (T0 + 70 * S, T0 + 70 * S + timedelta(milliseconds=9))
    assert anomaly.model_version == 1
    assert detector.stats.traces_checked == 2
    assert detector.stats.traces_alerting == 1
    assert detector.pending()[1] == 0


def test_a_traces_lines_are_put_in_time_order_whatever_order_they_came_in() -> None:
    detector = Detector(models())
    lines = checkout(T0 + 70 * S, "t1", "db error")
    found = traces(feed(detector, [line(at=T0), *reversed(lines), tick(T0 + 2 * MINUTE)]))

    assert found[0].keys == tuple(added.key for added in lines)


def test_a_trace_with_a_line_in_the_warm_up_is_never_judged() -> None:
    detector = Detector(models(), DetectorSettings(remember_traces=MINUTE))
    found = feed(
        detector,
        [
            line(at=T0 + 59 * S, trace_id="early"),
            line(at=T0 + 61 * S, trace_id="early"),
            line(at=T0 + 62 * S, trace_id="late-start"),
            line(at=T0 + 63 * S, trace_id="late-start"),
            line(at=T0 + 50 * S, trace_id="late-start"),  # in the warm-up, after the fact
            # Watermark 120 s: IDs last seen before 60 s are forgotten. "late-start" is
            # remembered by its latest line (63 s), not by its warm-up one (50 s).
            tick(T0 + 135 * S),
            line(at=T0 + 136 * S, trace_id="late-start"),
            tick(T0 + 3 * MINUTE),
        ],
    )

    assert traces(found) == []
    assert detector.stats.traces_skipped == 2
    assert detector.stats.traces_checked == 0


def test_a_line_of_a_judged_trace_is_late_and_does_not_start_a_new_one() -> None:
    detector = Detector(models())
    feed(detector, [line(at=T0), *checkout(T0 + 70 * S, "t1"), tick(T0 + 91 * S)])
    found = feed(detector, [line(ORDERS, "straggler", at=T0 + 80 * S, trace_id="t1")])
    found += feed(detector, [tick(T0 + 5 * MINUTE)])

    assert detector.stats.late_trace_lines == 1
    assert traces(found) == []
    assert detector.stats.traces_checked == 1


def test_a_trace_id_is_forgotten_after_a_while() -> None:
    settings = DetectorSettings(remember_traces=MINUTE)
    detector = Detector(models(), settings)
    feed(detector, [line(at=T0), *checkout(T0 + 70 * S, "t1"), tick(T0 + 3 * MINUTE)])
    found = feed(detector, [*checkout(T0 + 3 * MINUTE, "t1"), tick(T0 + 4 * MINUTE)])

    assert [t.trace_id for t in traces(found)] == ["t1"]  # a new trace with the old ID
    assert detector.stats.traces_checked == 2


def test_lines_without_a_trace_go_only_to_their_window() -> None:
    detector = Detector(models())
    found = feed(detector, [line(at=T0), line(at=T0 + 61 * S), tick(T0 + 3 * MINUTE)])

    assert traces(found) == []
    assert detector.stats.traces_checked == 0
    assert detector.pending() == (1, 0)  # minute 3's window is still open


def test_finished_traces_come_out_oldest_first() -> None:
    detector = Detector(models())
    lines = [line(at=T0)]
    for n, second in enumerate([75, 61, 68, 61]):
        lines.append(line(SF, "x", at=T0 + second * S, trace_id=f"t{n}"))

    found = traces(feed(detector, [*lines, tick(T0 + 2 * MINUTE)]))

    assert [t.trace_id for t in found] == ["t1", "t3", "t2", "t0"]


# ---------------------------------------------------------------- new models


def test_new_models_judge_what_closes_after_the_swap() -> None:
    detector = Detector(models(threshold=1e9))
    feed(detector, [line(at=T0), line(SF, "x", at=T0 + 61 * S, trace_id="t1")])
    detector.swap(models(threshold=0.0, patterns=[["shop-storefront | info | x"]]))
    found = feed(detector, [tick(T0 + 2 * MINUTE + 15 * S)])

    assert all(w.alert and w.threshold == 0.0 for w in windows(found))
    assert traces(found) == []  # the new trace model knows the pattern
    assert detector.stats.traces_checked == 1


def test_models_with_another_window_length_cannot_be_swapped_in() -> None:
    detector = Detector(models())

    with pytest.raises(WindowLengthChangedError, match="0:01:00 to 0:00:30"):
        detector.swap(models(window_s=30))
    assert detector.window == MINUTE


def test_windows_follow_the_models_window_length() -> None:
    detector = Detector(models(window_s=30))
    found = feed(detector, [line(at=T0 + 10 * S), line(at=T0 + 40 * S), tick(T0 + 75 * S)])

    assert detector.scoring_from == T0 + 30 * S
    assert {(w.start, w.end) for w in windows(found)} == {(T0 + 30 * S, T0 + MINUTE)}


# ---------------------------------------------------------------- order of arrival


def normal_patterns() -> list[list[str]]:
    """Every pattern of half an hour of normal made-up traffic."""
    keys: dict[str, list[str]] = {}
    for added in lines_of(shop_rows(T0 - 2 * 60 * MINUTE, 30, seed=99)):
        if added.trace_id is not None:
            keys.setdefault(added.trace_id, []).append(added.key)
    return [list(p) for p in sorted({tuple(sorted(k)) for k in keys.values()})]


def shuffled(lines: list[Line], seed: int, spread: timedelta) -> list[Line]:
    """`lines` in a new order, each up to `spread` behind lines written after it, and
    one in ten delivered twice (Kafka delivers at least once)."""
    rng = random.Random(seed)  # noqa: S311 - a test's shuffle, not a secret
    jitter = spread.total_seconds()
    timed = [(added.time + timedelta(seconds=rng.uniform(0, jitter)), added) for added in lines]
    timed += [(at + timedelta(seconds=rng.uniform(0, 1)), added) for at, added in timed[::10]]
    return [added for _, added in sorted(timed, key=lambda pair: pair[0])]


@pytest.mark.parametrize("seed", range(5))
def test_the_order_lines_arrive_in_within_the_lateness_changes_nothing(seed: int) -> None:
    rows = shop_rows(T0, 20, seed=seed, broken=[4, 5], silent_payments=[9], nothing=[13])
    lines = lines_of(rows)
    end = [tick(T0 + 30 * MINUTE)]
    patterns = normal_patterns()

    def verdicts(order: list[Line]) -> tuple[Counter[Finding], Detector]:
        detector = Detector(models(patterns=patterns, threshold=50.0))
        return Counter(feed(detector, [*order, *end])), detector

    in_order, first = verdicts(lines)
    out_of_order, second = verdicts(shuffled(lines, seed, spread=10 * S))

    assert out_of_order == in_order
    assert len(windows(in_order)) == 18 * len(SERVICES)  # 20 minutes, the first and 13 out
    faulty = {T0 + m * MINUTE for m in (4, 5, 9)}
    assert traces(in_order)
    assert {t.start.replace(second=0, microsecond=0) for t in traces(in_order)} <= faulty
    # Repeats of warm-up lines are dropped with them, not counted as repeats.
    assert second.stats.duplicates == sum(r.time >= T0 + MINUTE for r in lines[::10])
    assert second.stats.late_lines == second.stats.late_trace_lines == 0
    assert first.stats.traces_checked == second.stats.traces_checked


# ---------------------------------------------------------------- judged until (ADR 0040)


class Judged:
    """Checks, after each step, what a reader of the anomalies topic relies on: once
    `judged_until` has passed a time, no verdict ending at or before it comes later, and
    `judged_until` never goes back."""

    def __init__(self, detector: Detector) -> None:
        self.detector = detector
        self.until: datetime | None = None
        self.findings = 0

    def check(self, found: list[Finding]) -> list[Finding]:
        for finding in found:
            assert self.until is None or finding.end > self.until, (finding, self.until)
        self.findings += len(found)
        now = self.detector.judged_until
        assert self.until is None or (now is not None and now >= self.until)
        self.until = now
        return found


def test_judged_until_is_the_closed_windows_or_the_watermark_less_trace_idle() -> None:
    detector = Detector(models(), sources=["0", "1"])
    detector.add(line(at=T0 + 10 * S), "0")

    assert detector.judged_until is None  # source 1 is not heard from: no clock yet
    for source in detector.sources:
        detector.progress(source, T0 + 3 * MINUTE + 17 * S)
    # Every window before 3:00 is closed, but a trace whose last line is 2:58 waits until
    # the watermark (3:02) is 5 s past it.
    assert detector.watermark == T0 + 3 * MINUTE + 2 * S
    assert detector.judged_until == T0 + 2 * MINUTE + 57 * S
    for source in detector.sources:
        detector.progress(source, T0 + 3 * MINUTE + 30 * S)
    assert detector.judged_until == T0 + 3 * MINUTE  # now the windows are behind


@pytest.mark.parametrize("seed", range(4))
def test_no_verdict_comes_after_judged_until_passed_it(seed: int) -> None:
    rows = shop_rows(T0, 12, seed=seed, broken=[4, 5], silent_payments=[8])
    lines = [*lines_of(rows), tick(T0 + 20 * MINUTE)]
    detector = Detector(models(patterns=normal_patterns(), threshold=50.0))
    judged = Judged(detector)

    found = [f for added in lines for f in judged.check(detector.add(added))]

    assert traces(found)
    assert len(windows(found)) == 11 * len(SERVICES)  # the first minute is a warm-up
    assert judged.until == T0 + 19 * MINUTE  # the tick at 20:00 closed the minutes before


# ---------------------------------------------------------------- sources (Kafka partitions)


def test_the_clock_waits_for_the_source_furthest_behind() -> None:
    detector = Detector(models(), sources=["0", "1"])
    early = [line(at=T0 + 10 * S), line(at=T0 + 70 * S), line(at=T0 + 5 * MINUTE)]
    feed_from(detector, "0", early)  # source 0 is read ahead
    found = detector.add(line(ORDERS, "x", at=T0 + 12 * S), "1")

    assert found == []
    assert detector.watermark == T0 - 3 * S  # source 1's 12 s, less the lateness
    found = detector.add(line(ORDERS, "x", at=T0 + 2 * MINUTE + 15 * S), "1")

    assert {(w.start, w.service, w.lines) for w in windows(found)} == {
        (T0 + MINUTE, ORDERS, 0),
        (T0 + MINUTE, PAYMENTS, 0),
        (T0 + MINUTE, SF, 1),
    }
    assert detector.stats.late_lines == 0


def test_progress_markers_move_a_silent_source_on() -> None:
    detector = Detector(models(), sources=["0", "1"])
    detector.add(line(at=T0 + 10 * S), "0")
    detector.progress("1", T0 + 10 * S)  # no lines in source 1: its service is silent
    found = feed_from(detector, "0", [line(at=T0 + 70 * S), line(at=T0 + 2 * MINUTE + 15 * S)])

    assert found == []  # source 1 is at its marker's 10 s still
    assert detector.watermark == T0 - 5 * S
    found = detector.progress("1", T0 + 2 * MINUTE + 15 * S)

    assert {(w.start, w.service, w.lines) for w in windows(found)} == {
        (T0 + MINUTE, ORDERS, 0),
        (T0 + MINUTE, PAYMENTS, 0),
        (T0 + MINUTE, SF, 1),
    }
    assert detector.watermark == T0 + 2 * MINUTE


def test_a_source_whose_lines_are_not_read_yet_holds_the_clock_back() -> None:
    """Minutes of lines at once, after every source was read to its end: the source read
    first does not run the clock ahead, as the others' markers come after their lines."""
    detector = Detector(models(), sources=["0", "1", "2"])
    detector.add(line(at=T0 + 10 * S), "0")
    detector.add(line(ORDERS, "x", at=T0 + 20 * S), "1")
    for source in detector.sources:
        detector.progress(source, T0 + 20 * S)
    assert detector.watermark == T0 + 5 * S
    burst = [T0 + MINUTE + n * 10 * S for n in range(18)]  # three minutes

    found = feed_from(detector, "0", [line(at=t) for t in burst])
    found += detector.progress("0", burst[-1])
    found += feed_from(detector, "1", [line(ORDERS, "x", at=t + S) for t in burst])

    assert found == []  # source 2, which has no lines, is at its last marker
    assert detector.watermark == T0 + 5 * S
    found = detector.progress("1", burst[-1] + S) + detector.progress("2", burst[-1] + S)

    assert {(w.start, w.service, w.lines) for w in windows(found)} == {
        (T0 + MINUTE * m, service, 6 * (service != PAYMENTS))
        for m in (1, 2)
        for service in SERVICES
    }
    assert detector.watermark == burst[-1] - 15 * S  # source 0's last line
    assert detector.stats.late_lines == 0


def test_a_marker_behind_a_sources_latest_line_does_not_move_it_back() -> None:
    detector = Detector(models(), sources=["0", "1"])
    feed_from(detector, "0", [line(at=T0 + 10 * S), line(at=T0 + 70 * S)])
    detector.add(line(ORDERS, "x", at=T0 + 2 * MINUTE + 15 * S), "1")

    # An older marker, as after log-ingestor restarted: source 1 stays at 2:15.
    assert detector.progress("1", T0 + 30 * S) == []  # source 0 is behind, at 70 s
    found = detector.progress("0", T0 + 2 * MINUTE + 15 * S)

    assert {w.start for w in windows(found)} == {T0 + MINUTE}
    assert detector.watermark == T0 + 2 * MINUTE


def test_markers_alone_start_nothing() -> None:
    detector = Detector(models(), sources=["0", "1"])

    assert detector.progress("0", T0 + 5 * MINUTE) == []
    assert detector.progress("1", T0 + 5 * MINUTE) == []
    assert (detector.watermark, detector.scoring_from) == (None, None)
    detector.add(line(at=T0 + 4 * MINUTE), "0")

    # The first line starts the clock: its minute is the warm-up.
    assert detector.scoring_from == T0 + 5 * MINUTE
    assert detector.watermark == T0 + 4 * MINUTE + 45 * S
    assert detector.stats.lines == detector.stats.warmup_lines == 1


def test_nothing_is_judged_until_every_source_is_heard_from() -> None:
    detector = Detector(models(), sources=["0", "1", "2"])
    ahead = [line(at=T0 + 3 * MINUTE + n * S) for n in range(0, 120, 10)]

    assert feed_from(detector, "0", ahead) == []
    assert detector.progress("1", T0 + 3 * MINUTE) == []
    assert (detector.watermark, detector.scoring_from, detector.waiting) == (None, None, 12)
    detector.add(line(ORDERS, "x", at=T0 + 30 * S), "2")

    # The first window is the one after the earliest line, whichever source gave it.
    assert detector.scoring_from == T0 + MINUTE
    assert detector.watermark == T0 + 15 * S
    assert detector.waiting == 0
    assert detector.stats.lines == 13
    assert detector.stats.warmup_lines == 1
    assert detector.stats.late_lines == 0


def test_the_watermark_never_goes_back() -> None:
    detector = Detector(models(), sources=["0", "1"])
    detector.add(line(at=T0 + 10 * S), "0")
    detector.progress("1", T0 + 10 * S)
    detector.add(line(at=T0 + 2 * MINUTE), "0")
    detector.progress("1", T0 + 2 * MINUTE)
    assert detector.watermark == T0 + MINUTE + 45 * S

    # A line of source 1 behind its marker, but within the lateness: it counts.
    detector.add(line(ORDERS, "x", at=T0 + MINUTE + 50 * S), "1")

    assert detector.watermark == T0 + MINUTE + 45 * S
    assert detector.stats.late_lines == 0
    assert detector.pending() == (2, 0)  # the windows of 1 and 2 minutes are open


def test_sources_must_be_known() -> None:
    detector = Detector(models(), sources=["0", "1"])

    with pytest.raises(UnknownSourceError, match="no source '9'"):
        detector.add(line(), "9")
    with pytest.raises(UnknownSourceError, match="no source '9'"):
        detector.progress("9", T0)
    with pytest.raises(UnknownSourceError):
        detector.add(line())  # the default source is not one of them
    assert detector.stats.lines == 0
    with pytest.raises(ValueError, match="at least one source"):
        Detector(models(), sources=[])


def read_like_kafka(
    detector: Detector, lines: list[Line], seed: int
) -> tuple[list[Finding], dict[str, str]]:
    """As log-ingestor writes them (ADR 0039): each service's lines go to one of the
    detector's sources (two may share one, or none), as Kafka partitions by key, in
    batches of random size, each followed by a progress marker in every source. Writing
    and reading take turns at random, and the sources are read in turns of random
    length, so a source is often read to its end before the next batch comes."""
    rng = random.Random(seed)  # noqa: S311 - a test's shuffle, not a secret
    of_service = {service: rng.choice(detector.sources) for service in SERVICES}
    judged = Judged(detector)  # and what judged_until promises holds all along
    queues: dict[str, deque[Line | datetime]] = {source: deque() for source in detector.sources}
    unwritten = deque(lines)
    latest: datetime | None = None
    found: list[Finding] = []
    while unwritten or any(queues.values()):
        if unwritten and rng.random() < 0.3:  # log-ingestor writes a batch
            for _ in range(min(len(unwritten), rng.randint(1, 400))):
                added = unwritten.popleft()
                queues[of_service[added.service]].append(added)
                latest = added.time if latest is None else max(latest, added.time)
            assert latest is not None  # a batch has a line at least
            for queue in queues.values():
                queue.append(latest)
            continue
        source = rng.choice(detector.sources)
        queue = queues[source]
        for _ in range(min(len(queue), rng.randint(1, 400))):
            message = queue.popleft()
            if isinstance(message, datetime):
                found += judged.check(detector.progress(source, message))
            else:
                found += judged.check(detector.add(message, source))
    return found, of_service


@pytest.mark.parametrize("seed", range(8))
def test_how_lines_are_spread_over_sources_and_read_changes_nothing(seed: int) -> None:
    rows = shop_rows(T0, 20, seed=seed, broken=[4, 5], silent_payments=[9, 10], nothing=[13])
    lines = [*lines_of(rows), tick(T0 + 30 * MINUTE)]
    patterns = normal_patterns()

    one = Detector(models(patterns=patterns, threshold=50.0))
    in_one = Counter(feed(one, lines))
    several = Detector(models(patterns=patterns, threshold=50.0), sources=["0", "1", "2"])
    found, of_service = read_like_kafka(several, lines, seed)

    assert Counter(found) == in_one, of_service
    assert len(windows(in_one)) == 18 * len(SERVICES)
    assert traces(in_one)
    assert several.scoring_from == one.scoring_from
    assert several.watermark == one.watermark
    assert several.stats == one.stats
