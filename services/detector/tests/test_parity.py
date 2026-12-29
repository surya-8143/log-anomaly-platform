"""The detector gives what logad computes from the same lines (ADR 0035).

The models were trained and checked on what ``logad export`` makes of the stored lines,
so the detector must build the same keys, rows and traces from the live ones, and come
to the same verdicts: logad is the reference here.

- **Made-up traffic** with faults, through models logad trained (`trained` fixture).
- **The real dev set** (2026-12-16, real faults) through the real models, when the DVC
  outputs are on this machine (they are not in git, so CI skips it).
- **What it keeps for the training** (ADR 0104): the same minutes and patterns, and, once
  read back from Postgres (``logad training-data``), the same models.
- **The export's SQL**, on lines stored in Postgres by log-ingestor's own code, against
  the detector's reading of the same attributes.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from detector.detect import Detector, Finding, Stats, TraceAnomaly, WindowScore
from detector.lines import Line, line_from
from detector.models import Models
from detector.store import Store as DetectorStore
from detector.training import TrainingMinute
from detector_testing import MINUTE, PAYMENTS, T0, Trained, export, lines_of, shop_rows
from ingestor_testing import Database, database_container
from log_ingestor.events import LogEvent
from log_ingestor.store import Store
from logad import shop_traces as st
from logad import shop_windows as sw
from logad.runtime import PCARuntime
from logad.shop import Dataset, read_platform_db, with_keys
from logad.training_data import build_training, read_training

ROOT = Path(__file__).resolve().parents[3]
DEV_SET = ROOT / "ml" / "data" / "processed" / "shop" / "chaos-checks"
MODELS = ROOT / "ml" / "data" / "models"


def run(models: Models, lines: Sequence[Line]) -> tuple[list[Finding], Detector]:
    """Every line, then one an hour later, so that everything before it is final."""
    detector = Detector(models, keep_training=True)
    found = [finding for added in lines for finding in detector.add(added)]
    end = max(added.time for added in lines) + timedelta(hours=1)
    found += detector.add(Line(event_id="f" * 32, time=end, service=PAYMENTS, severity="info",
                               template="the end"))  # fmt: skip
    return found, detector


def check_windows(
    found: Sequence[Finding], windows: pl.DataFrame, folder: Path, scoring_from: datetime
) -> int:
    """The detector scored exactly logad's windows from `scoring_from` on, with the
    scores logad's runtime gives their feature rows. Returns how many alert."""
    manifest = json.loads((folder / "windows.json").read_text(encoding="utf-8"))
    judged = windows.filter(pl.col("start") >= scoring_from)
    scored = {(w.service, w.start): w for w in found if isinstance(w, WindowScore)}
    assert len(scored) == sum(isinstance(w, WindowScore) for w in found)  # each once
    assert set(scored) == set(judged.select("service", "start").iter_rows())
    alerts = 0
    for service, entry in manifest["services"].items():
        own = judged.filter(pl.col("service") == service).sort("start")
        keys = sw.keys_of(entry["features"])
        runtime = PCARuntime(folder / entry["file"])
        expected = runtime.score_counts(sw.feature_matrix(own, keys))
        mine = [scored[service, start] for start in own.get_column("start")]

        np.testing.assert_allclose([w.score for w in mine], expected, rtol=1e-9, atol=1e-12)
        assert [w.alert for w in mine] == (expected >= entry["threshold"]).tolist()
        assert [w.lines for w in mine] == own.get_column("lines").to_list()
        assert [w.errors for w in mine] == own.get_column("errors").to_list()
        known = set(keys)
        for w, written in zip(mine, own.get_column("keys").to_list(), strict=True):
            unseen = Counter(k for k in written if k not in known)
            top = sorted(unseen.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            assert w.unseen == tuple(top)
        alerts += sum(w.alert for w in mine)
    return alerts


def check_traces(
    found: Sequence[Finding], traces: pl.DataFrame, folder: Path, scoring_from: datetime,
    stats: Stats,
) -> int:  # fmt: skip
    """The detector judged exactly logad's traces from `scoring_from` on, and the ones
    logad's lookup flags are its anomalies, with the same lines. Returns how many."""
    manifest = json.loads((folder / "traces.json").read_text(encoding="utf-8"))
    lookup = st.Lookup({tuple(p["keys"]): p["count"] for p in manifest["patterns"]})
    judged = st.with_patterns(traces.filter(pl.col("start") >= scoring_from))
    flagged = judged.filter(pl.Series(lookup.alerts(judged), dtype=pl.Boolean))
    anomalies = {a.trace_id: a for a in found if isinstance(a, TraceAnomaly)}
    known = set(lookup.keys)

    assert stats.traces_checked == judged.height
    assert stats.late_trace_lines == 0  # no trace lasted longer than trace_idle
    assert len(anomalies) == stats.traces_alerting
    assert set(anomalies) == set(flagged.get_column("trace_id"))
    for row in flagged.iter_rows(named=True):
        anomaly = anomalies[row["trace_id"]]
        assert (anomaly.start, anomaly.end) == (row["start"], row["end"])
        assert anomaly.keys == tuple(row["keys"])
        assert anomaly.services == tuple(row["services"])
        assert anomaly.errors == row["errors"]
        assert anomaly.new_keys == tuple(k for k in dict.fromkeys(row["pattern"]) if k not in known)
    return flagged.height


def check_training(
    minutes: Sequence[TrainingMinute], dataset: Dataset | pl.DataFrame, traces: pl.DataFrame,
    scoring_from: datetime,
) -> None:  # fmt: skip
    """What the detector keeps for the training (ADR 0104) is what logad says of the same
    lines: each service's minute, to the last bit, and how many traces had each pattern."""
    windows = dataset if isinstance(dataset, pl.DataFrame) else dataset.windows
    kept = {(w.service, w.start): w for minute in minutes for w in minute.windows}
    judged = windows.filter(pl.col("start") >= scoring_from)
    assert set(kept) == set(judged.select("service", "start").iter_rows())
    for row in judged.iter_rows(named=True):
        mine = asdict(kept[row["service"], row["start"]])
        assert mine == {**{name: row[name] for name in mine}, "keys": Counter(row["keys"])}

    patterns = {(t.start, t.pattern): (t.traces, t.errors) for m in minutes for t in m.traces}
    expected = (
        st.with_patterns(traces.filter(pl.col("start") >= scoring_from))
        .group_by(pl.col("end").dt.truncate("60s"), "pattern")
        .agg(pl.len(), pl.col("errors").unique().implode())
    )
    assert patterns == {(at, tuple(p)): (n, e[0]) for at, p, n, e in expected.iter_rows()}


# ---------------------------------------------------------------- made-up traffic


def test_the_detector_gives_logads_verdicts_on_made_up_faults(trained: Trained) -> None:
    rows = shop_rows(
        T0, 40, seed=7, broken=[5, 6], silent_payments=[12], nothing=[18, 19], slow=[22, 23],
        new_route=[25, 30],
    )  # fmt: skip
    dataset = export(rows, T0, 40)
    models = Models.load(trained.traces, trained.windows, trace_version=1, window_version=1)

    found, detector = run(models, lines_of(rows))
    scoring_from = detector.scoring_from
    assert scoring_from == T0 + MINUTE

    window_alerts = check_windows(found, dataset.windows, trained.windows, scoring_from)
    trace_alerts = check_traces(found, dataset.traces, trained.traces, scoring_from, detector.stats)
    # Not vacuous: the faults made both models alert.
    assert window_alerts > 0
    assert trace_alerts > 0
    assert detector.stats.windows_silent >= 2  # minutes 18 and 19
    check_training(detector.take_training(), dataset, dataset.traces, scoring_from)


def test_the_order_lines_arrive_in_does_not_change_logads_verdicts(trained: Trained) -> None:
    rows = shop_rows(T0, 15, seed=8, broken=[5], slow=[9])
    models = Models.load(trained.traces, trained.windows)
    lines = lines_of(rows)
    # Each line as far behind the next service's as the lateness allows (15 s).
    late = sorted(lines, key=lambda added: (added.time + timedelta(seconds=14.9) * (
        added.service == "shop-orders"), added.event_id))  # fmt: skip

    in_order, _ = run(models, lines)
    out_of_order, detector = run(models, late)

    assert Counter(out_of_order) == Counter(in_order)
    assert detector.stats.late_lines == 0
    dataset = export(rows, T0, 15)
    assert detector.scoring_from is not None
    check_training(detector.take_training(), dataset, dataset.traces, detector.scoring_from)


# ---------------------------------------------------------------- the real dev set


def real_files() -> tuple[Path, Path]:
    windows, traces = MODELS / "shop_windows", MODELS / "shop_traces"
    needed = [DEV_SET / "events.parquet", windows / "windows.json", traces / "traces.json"]
    missing = [p for p in needed if not p.is_file()]
    if missing:
        pytest.skip(f"no DVC outputs here ({missing[0]}): run `task ml:repro` to make them")
    return windows, traces


def test_the_detector_gives_logads_verdicts_on_the_real_dev_set() -> None:
    windows_dir, traces_dir = real_files()
    events = pl.read_parquet(DEV_SET / "events.parquet").sort("time", "service", "event_id")
    lines = lines_of(events.to_dicts())
    assert [added.key for added in lines] == events.get_column("key").to_list()

    found, detector = run(Models.load(traces_dir, windows_dir), lines)
    assert detector.scoring_from is not None

    windows = pl.read_parquet(DEV_SET / "windows.parquet")
    traces = pl.read_parquet(DEV_SET / "traces.parquet")
    assert check_windows(found, windows, windows_dir, detector.scoring_from) > 0
    assert check_traces(found, traces, traces_dir, detector.scoring_from, detector.stats) > 0
    check_training(detector.take_training(), windows, traces, detector.scoring_from)


# ---------------------------------------------------------------- the next models


def test_models_trained_on_what_was_kept_are_those_trained_on_the_lines(
    trained: Trained, database: Database
) -> None:
    rows = shop_rows(T0, 90, seed=9, broken=[40], nothing=[60, 61], slow=[70], new_route=[20, 80])
    found, detector = run(Models.load(trained.traces, trained.windows), lines_of(rows))
    store = DetectorStore(database.url)
    try:
        store.save([], [], T0, detector.take_training())
    finally:
        store.close()

    kept = build_training(read_training(database.url, margin_s=120))

    assert found
    assert detector.scoring_from is not None
    dataset = export(rows, T0, 90)
    judged = pl.col("start") >= detector.scoring_from
    settings = sw.WindowSettings()
    from_lines, _ = sw.roles(dataset.windows.filter(judged), settings.train_share)
    from_kept, _ = sw.roles(kept.windows, settings.train_share)
    for service in from_lines.get_column("service").unique():
        expected = sw.train_service(from_lines, service, "pca", settings)
        model = sw.train_service(from_kept, service, "pca", settings)
        assert (model.keys, model.threshold) == (expected.keys, expected.threshold)
        assert model.always == expected.always
        np.testing.assert_array_equal(model.score(from_kept), expected.score(from_lines))
        assert sw.normal_of(model, from_kept) == sw.normal_of(expected, from_lines)
    traces = st.with_patterns(dataset.traces.filter(judged))
    assert st.Lookup.fit(st.with_patterns(kept.traces)) == st.Lookup.fit(traces)


# ---------------------------------------------------------------- the export's SQL

#: Attributes as the Collector and the shop can send them, odd ones included.
ATTRIBUTES: list[dict[str, Any]] = [
    {"method": "POST", "route": "/orders", "status_code": 201.0, "duration_ms": 12.5},
    {"method": "GET", "route": "/healthz", "status_code": 200, "duration_ms": 1},
    {"route": "/orders", "status_code": 200.5},  # half away from zero: 201
    {"route": "/orders", "status_code": 201.5},  # 202, not to even
    {"route": "/orders", "status_code": -0.5},
    {"route": "/orders", "status_code": 499.4999},
    {"route": "/orders", "status_code": 0.30000000000000004},
    {"route": "/orders", "status_code": "201", "duration_ms": "slow"},
    {"route": "/orders", "status_code": True, "duration_ms": False},
    {"route": "/orders", "status_code": None, "duration_ms": None},
    {"route": "/orders", "status_code": [201], "duration_ms": {"ms": 3}},
    {"method": 7, "route": ["/orders"], "status_code": 503},
    {"method": "GET", "route": None},
    {"method": "GET", "status_code": 200.0},  # no route: not a request
    {},
]


def stored_event(n: int, attributes: dict[str, Any]) -> LogEvent:
    at = T0 + n * timedelta(seconds=1, microseconds=7)
    nanos = (at - datetime(1970, 1, 1, tzinfo=at.tzinfo)) // timedelta(microseconds=1) * 1000
    return LogEvent(
        event_id=f"{n + 1:032x}",
        time_unix_nano=nanos + 999,  # Postgres keeps microseconds; so does LogEvent.time
        service="shop-orders",
        severity="info" if n % 3 else None,
        message="request completed",
        attributes=attributes,
        trace_id=None,
        span_id=None,
        stream="stdout",
    )


def test_the_detector_reads_attributes_as_the_exports_sql_does(docker: None) -> None:
    events = [stored_event(n, attributes) for n, attributes in enumerate(ATTRIBUTES)]
    with database_container() as database:
        store = Store(database.url)
        try:
            store.save_batch([(e, 1) for e in events], {1: "request completed"}, None)
        finally:
            store.close()
        read = read_platform_db(database.url, 60, 0, since=T0, until=T0 + MINUTE)

    exported = with_keys(read.lines).to_dicts()
    assert len(exported) == len(events)
    for event, row in zip(events, exported, strict=True):
        line = line_from(
            event_id=event.event_id,
            time=event.time,
            service=event.service,
            severity=event.severity,
            template="request completed",
            attributes=event.attributes,
            trace_id=event.trace_id,
        )
        assert line.event_id == row["event_id"]
        assert line.time == row["time"]
        read_back = (row["method"], row["route"], row["status_code"], row["duration_ms"])
        assert (line.method, line.route, line.status_code, line.duration_ms) == read_back, (
            event.attributes
        )
        assert line.key == row["key"]
