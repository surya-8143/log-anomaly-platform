"""Model-behaviour tests (task 5.7, ADR 0044): the deployed models, on real minutes.

`fixtures/deployed/` is a copy of the shop's deployed models. `fixtures/recorded/` holds
real minutes of chaos campaign 4, chosen by rule, each with the verdicts the live detector
gave then, with shop_windows 2 and shop_traces 1 (`task ml:record-behaviour`). Each minute
is replayed through the detector's core with the copy:

- a normal minute must raise nothing, neither a window nor a trace;
- a fault's minute must raise something, and exactly what the live detector raised;
- the minute shop_windows 2 got wrong (`known_wrong`), a quiet storefront minute, must
  raise nothing too, as it does since ADR 0095.

Normal minutes changed a little ask what ADR 0095 promises: a machine a fraction of a
millisecond slower raises nothing, and a service that writes nothing always does.

After retraining the shop's models: `task detector:copy-models`, then run these.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from detector.detect import ONE_SOURCE, Detector, Finding, TraceAnomaly, WindowScore
from detector.lines import Line, line_from
from detector.models import Models

FIXTURES = Path(__file__).parent / "fixtures"
DEPLOYED = FIXTURES / "deployed"
RECORDED = FIXTURES / "recorded"
TRAINED = Path(__file__).parents[3] / "ml" / "data" / "models"  # DVC outputs, not in git
MODELS = ("shop_traces", "shop_windows")
MINUTE = timedelta(minutes=1)
SCENARIOS = {  # chaos-controller's (scenarios.py)
    "db_latency",
    "db_outage",
    "error_spike",
    "memory_leak",
    "payments_crash",
    "slow_payments",
}


def deployed() -> Models:
    return Models.load(DEPLOYED / "shop_traces", DEPLOYED / "shop_windows")


def read(path: Path) -> dict[str, Any]:
    case: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return case


def lines_of(case: dict[str, Any]) -> list[Line]:
    """The case's lines, read as the detector reads logs.parsed (lines.line_from)."""
    return [
        line_from(
            event_id=f"{case['name']}-{n}",
            time=datetime.fromisoformat(time),
            service=service,
            severity=severity,
            template=template,
            attributes=attributes,
            trace_id=trace_id,
        )
        for n, (time, service, severity, template, attributes, trace_id) in enumerate(case["lines"])
    ]


def replay(case: dict[str, Any], lines: list[Line] | None = None) -> tuple[list[str], list[str]]:
    """The services whose windows alert in the case's minute, and the traces that alert,
    when the detector's core reads the case's lines (or `lines`) with the deployed models."""
    minute = datetime.fromisoformat(case["minute"])
    detector = Detector(deployed())
    # A line 3 minutes before starts the clock. Its minute is the warm-up, so the
    # minute before the case's, which holds the start of some of its traces, is judged.
    start = line_from(
        event_id="start",
        time=minute - 3 * MINUTE,
        service="shop-payments",
        severity="info",
        template="tick",
        attributes={},
        trace_id=None,
    )
    found: list[Finding] = detector.add(start)
    for added in lines_of(case) if lines is None else lines:
        found += detector.add(added)
    found += detector.progress(ONE_SOURCE, minute + 4 * MINUTE)  # past every line and trace
    assert detector.stats.late_lines == detector.stats.late_trace_lines == 0
    alerting = sorted(
        f.service for f in found if isinstance(f, WindowScore) and f.start == minute and f.alert
    )
    traces = sorted(f.trace_id for f in found if isinstance(f, TraceAnomaly))
    return alerting, traces


def _cases(*names: str) -> list[Any]:
    """The recorded cases, or those with these names."""
    return [
        pytest.param(path, id=f"{path.parent.name}/{path.stem}")
        for path in sorted(RECORDED.glob("campaign-*/*.json"))
        if not names or path.stem in names
    ]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- the copy


def test_the_copy_is_the_trained_models() -> None:
    if not all((TRAINED / name).is_dir() for name in MODELS):
        pytest.skip("no trained models here (ml/data/models is DVC's, not in git)")
    for name in MODELS:
        trained = {p.name: _sha256(p) for p in (TRAINED / name).iterdir()}
        copied = {p.name: _sha256(p) for p in (DEPLOYED / name).iterdir()}
        assert copied == trained, (
            f"ml/data/models/{name} changed: run `task detector:copy-models`, then these tests"
        )


def test_the_copy_loads_as_the_detector_loads_models() -> None:
    models = deployed()

    assert sorted(models.windows.services) == ["shop-orders", "shop-payments", "shop-storefront"]
    assert models.windows.window == MINUTE
    assert len(models.traces.patterns) == 15


def test_the_copy_knows_what_was_normal_so_that_drift_can_be_measured() -> None:
    """Without it the detector runs as well, and says nothing (ADR 0103)."""
    for service, model in deployed().windows.services.items():
        assert model.normal is not None, service
        assert sum(model.normal.lines.values()) > 20_000
        assert sum(model.normal.score_minutes) > 350  # the last quarter of the baseline


def test_the_recording_has_normal_traffic_and_every_scenario() -> None:
    names = {path.stem for path in RECORDED.glob("campaign-*/*.json")}

    assert {"normal-quiet", "normal-busy", "false-alarm"} <= names
    assert names >= SCENARIOS


# ---------------------------------------------------------------- recorded minutes


@pytest.mark.parametrize("path", _cases())
def test_a_recorded_minute_gets_the_right_verdicts(path: Path) -> None:
    case = read(path)
    alerting, traces = replay(case)

    if case["fault"] is None:
        assert (alerting, traces) == ([], [])  # normal traffic raises nothing
    else:
        assert alerting or traces  # a fault's symptoms raise something
    if not case["known_wrong"]:
        # Exactly what the live detector raised in that minute.
        assert alerting == case["verdicts"]["windows"]
        assert traces == sorted(case["verdicts"]["traces"])


NORMAL = _cases("normal-quiet", "normal-busy", "false-alarm")


@pytest.mark.parametrize("slower_ms", [0.24, 1.0, 3.0])
@pytest.mark.parametrize("path", NORMAL)
def test_a_normal_minute_on_a_slightly_slower_machine_raises_nothing(
    path: Path, slower_ms: float
) -> None:
    """0.24 ms is what Kubernetes added to every request on this laptop: shop_windows 2
    called 77 % of the storefront's minutes there anomalies (ADR 0094, 0095). A small server
    may well add 3."""
    case = read(path)
    slower = [
        each
        if each.duration_ms is None
        else replace(each, duration_ms=each.duration_ms + slower_ms)
        for each in lines_of(case)
    ]

    assert replay(case, slower) == ([], [])


@pytest.mark.parametrize("silent", ["shop-orders", "shop-payments", "shop-storefront"])
@pytest.mark.parametrize("path", NORMAL)
def test_a_service_that_writes_nothing_alerts(path: Path, silent: str) -> None:
    case = read(path)

    alerting, _ = replay(case, [each for each in lines_of(case) if each.service != silent])

    assert silent in alerting


def test_a_checkout_that_failed_on_the_database_is_flagged_and_a_paid_one_is_not() -> None:
    """The plan's example, with real requests: a known bad sequence is flagged, a known
    normal one is not."""
    model = deployed().traces
    by_trace: dict[str, list[Line]] = defaultdict(list)
    for name in ("db_outage", "normal-busy"):
        for added in lines_of(read(RECORDED / "campaign-4" / f"{name}.json")):
            if added.trace_id is not None:
                by_trace[added.trace_id].append(added)

    def checkout(*must: str) -> tuple[str, ...]:
        """The keys of the first checkout (in time) whose keys include all of `must`."""
        found = sorted(
            (
                lines
                for lines in by_trace.values()
                if all(any(m in each.key for each in lines) for m in must)
            ),
            key=lambda lines: min(each.time for each in lines),
        )
        return tuple(each.key for each in sorted(found[0], key=lambda each: each.time))

    failed = model.check(checkout("database error", "checkout failed"))
    paid = model.check(checkout("order paid", "POST /checkout 201"))

    assert failed.alert
    assert "shop-orders | error | database error" in failed.new_keys
    assert not paid.alert
    assert paid.new_keys == ()
