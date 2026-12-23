"""The detector finds what became final in queues, not by looking at everything (ADR 0075).

`ScanningDetector` is the detector as it was before: after each line it looks at every
open trace and every remembered ID. That is slow, but plainly right, so it is the
reference. The detector must give exactly what it gives, in the same order, on any
lines and markers, including the ones that make a queue entry stale:

- a later line of an open trace (its entry comes up before it is due);
- a line in the warm-up for an open trace (the trace is dropped, its entry stays);
- a trace ID coming back after it was forgotten (a new trace, a new entry);
- a skipped ID seen again later (it is remembered for longer than its entry says).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from detector.detect import (
    Detector,
    DetectorSettings,
    Finding,
    TraceAnomaly,
    WindowScore,
    _Clock,
)
from detector.lines import Line
from detector.windows import window_start
from detector_testing import ORDERS, PAYMENTS, SERVICES, SF, T0, line, models

S = timedelta(seconds=1)
MS = timedelta(milliseconds=1)
#: Short times, so that windows close, traces finish and IDs are forgotten within a
#: few dozen lines (remember_traces must cover lateness + trace_idle).
SHORT = DetectorSettings(
    lateness=timedelta(seconds=2),
    trace_idle=timedelta(seconds=1),
    remember_traces=timedelta(seconds=4),
)
WINDOW_S = 10
SOURCES = ("p0", "p1")
TRACE_IDS = (None, "a", "b", "c", "d")  # few, so that IDs come back


class ScanningDetector(Detector):
    """The detector before ADR 0075: `_advance` looks at every open trace and every
    remembered ID after each line (the code as it was)."""

    def _advance(self, clock: _Clock) -> Iterator[Finding]:
        time = self._time()
        if time is None:
            return
        watermark = time - self.settings.lateness
        if clock.watermark is not None:
            watermark = max(watermark, clock.watermark)
        clock.watermark = watermark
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


@st.composite
def steps(draw: st.DrawFn) -> list[tuple[str, str, Line | timedelta]]:
    """Lines and markers from two sources: time mostly moves on, sometimes jumps, and a
    line may be late, very late (into the warm-up) or sent again."""
    made: list[tuple[str, str, Line | timedelta]] = []
    sent: list[Line] = []
    now = 0
    for _ in range(draw(st.integers(1, 80))):
        now += draw(st.sampled_from([0, 50, 200, 700, 1500, 3000, 9000]))
        source = draw(st.sampled_from(SOURCES))
        kind = draw(st.sampled_from(["line", "line", "line", "line", "again", "marker"]))
        if kind == "marker":
            made.append(("marker", source, now * MS))
        elif kind == "again" and sent:
            made.append(("line", source, draw(st.sampled_from(sent))))
        else:
            back = draw(st.sampled_from([0, 0, 100, 900, 2500, 6000, 15000]))
            added = line(
                draw(st.sampled_from(SERVICES)),
                draw(st.sampled_from(["checkout started", "order created", "tick"])),
                at=T0 + max(0, now - back) * MS,
                trace_id=draw(st.sampled_from(TRACE_IDS)),
            )
            sent.append(added)
            made.append(("line", source, added))
    return made


def run(detector: Detector, made: list[tuple[str, str, Line | timedelta]]) -> list[list[Finding]]:
    found = []
    for kind, source, what in made:
        if kind == "marker":
            assert isinstance(what, timedelta)
            found.append(detector.progress(source, T0 + what))
        else:
            assert isinstance(what, Line)
            found.append(detector.add(what, source))
    return found


@settings(max_examples=400, deadline=None)
@given(steps(), st.booleans())
def test_the_queues_find_exactly_what_looking_at_everything_finds(
    made: list[tuple[str, str, Line | timedelta]], last_marker: bool
) -> None:
    if last_marker:  # every source past everything: all is final
        made = [*made, *(("marker", s, timedelta(hours=1)) for s in SOURCES)]
    fast = Detector(models(window_s=WINDOW_S), SHORT, SOURCES)
    slow = ScanningDetector(models(window_s=WINDOW_S), SHORT, SOURCES)

    assert run(fast, made) == run(slow, made)  # each call's findings, in order
    assert fast.stats == slow.stats
    assert (fast.watermark, fast.judged_until) == (slow.watermark, slow.judged_until)
    now, then = fast.held(), slow.held()
    assert (now.windows, now.traces, now.trace_lines, now.remembered, now.waiting) == (
        then.windows,
        then.traces,
        then.trace_lines,
        then.remembered,
        then.waiting,
    )
    if last_marker:
        assert now.queued == 0  # nothing final is left in a queue


def test_the_reference_sees_traces_and_windows() -> None:
    """The property test above means something only if traces and windows come out."""
    made: list[tuple[str, str, Line | timedelta]] = [
        ("line", s, line(SERVICES[0], "order created", at=T0 + n * 700 * MS, trace_id=f"t{n // 2}"))
        for n, s in enumerate(SOURCES * 30)
    ]
    made += [("marker", s, timedelta(hours=1)) for s in SOURCES]
    found = [
        f
        for step in run(ScanningDetector(models(window_s=WINDOW_S), SHORT, SOURCES), made)
        for f in step
    ]

    assert any(isinstance(f, TraceAnomaly) for f in found)
    assert any(isinstance(f, WindowScore) for f in found)


def test_a_skipped_id_is_remembered_until_exactly_remember_traces_after_its_last_line() -> None:
    """A skipped trace's later line moves its time on, and its queue entry stays early.
    When the entry comes up, the ID stays remembered: up to the watermark at exactly
    `remember_traces` after its last line, a line of it is still the skipped trace's."""
    detector = Detector(models(window_s=WINDOW_S), SHORT)  # the warm-up ends at T0 + 10 s
    detector.add(line(PAYMENTS, "tick", at=T0))
    detector.add(line(SF, "checkout started", at=T0 + S, trace_id="a"))  # in the warm-up
    detector.add(line(ORDERS, "order created", at=T0 + 3 * S, trace_id="a"))  # queued at 1 s

    detector.add(line(PAYMENTS, "tick", at=T0 + 9 * S))  # the watermark: 7 s = 3 s + 4 s
    assert (detector.held().remembered, detector.held().queued) == (1, 1)
    detector.add(line(PAYMENTS, "payment approved", at=T0 + 9500 * MS, trace_id="a"))
    assert detector.stats.traces_skipped == 1  # still the same trace, not a second one
