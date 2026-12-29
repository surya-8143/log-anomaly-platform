"""Tests for what a retraining learns from (logad.training_data, logad training-data, ADR
0104): which minutes count as normal, the tables as the trainers take them, and reading a
real platform-db, filled through the detector's and the correlator's own stores.

That the minutes kept are those of ``logad export``, and give the same models, is the
detector's test_parity.py's."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandera.errors
import polars as pl
import psycopg
import pytest
from hypothesis import given
from hypothesis import strategies as st

from chaos_controller.cli import migrate as migrate_chaos
from correlator.cli import migrate as migrate_correlator
from detector.cli import migrate as migrate_detector
from detector.store import Store as DetectorStore
from detector.training import TrainingMinute, TrainingTraces, TrainingWindow
from ingestor_testing import database_container
from logad import cli, shop_traces, shop_windows, training_data
from logad.schemas import SHOP_TIME, validated
from logad.shop import ExportError, Period, conninfo, where, with_fault_ids
from logad.training_data import (
    INCIDENT_COLUMNS,
    TRACE_COLUMNS,
    WINDOW_COLUMNS,
    Kept,
    TrainingSet,
    build_training,
    export_training,
    labels,
    read_training,
)
from logad.training_schemas import TRAINING_TRACES, TRAINING_WINDOWS

T0 = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
S, MINUTE = timedelta(seconds=1), timedelta(minutes=1)
SF, ORDERS, PAYMENTS = "shop-storefront", "shop-orders", "shop-payments"
PAGE = f"{SF} | info | request completed | GET /products 200"
CREATED = f"{ORDERS} | info | order created"
FAILED = f"{ORDERS} | error | database error"


def window(minute: int, service: str, keys: Mapping[str, int]) -> dict[str, Any]:
    """A row as read from platform-db."""
    lines = sum(keys.values())
    errors = sum(n for key, n in keys.items() if " | error | " in key)
    return {
        "service": service,
        "start": T0 + minute * MINUTE,
        "end": T0 + (minute + 1) * MINUTE,
        "keys": sorted(keys),
        "key_lines": [keys[key] for key in sorted(keys)],
        "lines": lines,
        "errors": errors,
        "warnings": 0,
        "requests": 0,
        "server_errors": 0,
        "duration_p50_ms": None,
        "duration_p95_ms": None,
        "duration_max_ms": None,
    }


def spans(columns: Mapping[str, Any], *rows: tuple[Any, float, float]) -> pl.DataFrame:
    """(id, start, end), in minutes after T0."""
    return pl.DataFrame(
        [(name, T0 + start * MINUTE, T0 + end * MINUTE) for name, start, end in rows],
        schema=columns,
        orient="row",
    )


FAULT_SPAN = {"id": pl.Int64(), "start": SHOP_TIME, "end": SHOP_TIME}


def kept(
    windows: Sequence[Mapping[str, Any]],
    traces: Sequence[tuple[int, Sequence[str], int]] = (),
    faults: Sequence[tuple[int, float, float]] = (),
    incidents: Sequence[tuple[str, float, float]] = (),
    severity: str = "major",
) -> Kept:
    frame = pl.DataFrame(windows, schema=WINDOW_COLUMNS)
    named = {name: kind for name, kind in INCIDENT_COLUMNS.items() if name != "severity"}
    return Kept(
        Period(frame["start"].min(), frame["end"].max(), 60),  # type: ignore[arg-type]
        frame,
        pl.DataFrame(
            [
                (T0 + minute * MINUTE, sorted(keys), n, sum(" | error | " in k for k in keys))
                for minute, keys, n in traces
            ],
            schema=TRACE_COLUMNS,
            orient="row",
        ),
        spans(FAULT_SPAN, *faults),
        spans(named, *incidents).with_columns(severity=pl.lit(severity)),
    )


def normal_minutes(training: TrainingSet) -> list[int]:
    starts = training.minutes.filter("normal").get_column("start").to_list()
    return [(start - T0) // MINUTE for start in starts]


TEN = [window(n, ORDERS, {CREATED: n + 1}) for n in range(10)]

# ---------------------------------------------------------------- which minutes are normal


def test_a_minute_that_meets_a_fault_or_an_incident_is_not_normal() -> None:
    training = build_training(
        kept(TEN, faults=[(7, 1.5, 3.25)], incidents=[("a", 3.0, 4.0), ("b", 6.5, 8.0)])
    )

    assert normal_minutes(training) == [0, 4, 5, 8, 9]
    named = training.minutes.select("fault_id", "incident_id").rows()
    assert named[1:5] == [(7, None), (7, None), (7, "a"), (None, None)]
    assert named[6:9] == [(None, "b"), (None, "b"), (None, None)]
    # Every row says the same as its minute.
    for table in (training.windows, training.traces):
        both = table.join(training.minutes, on="start", suffix="_minute")
        assert both.height == table.height
        for name in ("fault_id", "incident_id", "normal"):
            assert both[name].equals(both[f"{name}_minute"], check_names=False)


def test_an_incident_ends_with_its_last_anomaly_and_a_fault_with_its_margin() -> None:
    """An incident's last minute ends where the next begins; a fault's end is a moment."""
    assert normal_minutes(build_training(kept(TEN, incidents=[("a", 2, 5)]))) == [
        0, 1, 5, 6, 7, 8, 9,
    ]  # fmt: skip
    assert normal_minutes(build_training(kept(TEN, faults=[(1, 2, 5)]))) == [0, 1, 6, 7, 8, 9]


def test_the_minutes_of_a_minor_incident_stay_normal() -> None:
    """Most are false alarms: a model that never saw them would repeat every one (ADR 0105)."""
    minor = build_training(kept(TEN, incidents=[("a", 3, 5)], severity="minor"))
    assert normal_minutes(minor) == list(range(10))
    assert minor.minutes["incident_id"].count() == 2  # still named

    both = kept(TEN, incidents=[("a", 3, 5)], severity="critical")
    later = kept(TEN, incidents=[("b", 4, 6)], severity="minor")
    mixed = replace(both, incidents=pl.concat([both.incidents, later.incidents]))
    training = build_training(mixed)
    assert normal_minutes(training) == [0, 1, 2, 5, 6, 7, 8, 9]  # 4 is in both: not normal


def test_once_the_shop_was_changed_incidents_may_count_as_normal_but_faults_never() -> None:
    data = kept(TEN, faults=[(1, 2, 2.5)], incidents=[("a", 0, 9)])

    assert normal_minutes(build_training(data)) == [9]
    changed = build_training(data, incidents_are_normal=True)
    assert normal_minutes(changed) == [0, 1, *range(3, 10)]
    assert changed.minutes["incident_id"].count() == 9  # still named


moment = st.integers(0, 30 * 60).map(lambda s: s / 60)


@given(st.lists(st.tuples(moment, moment).map(sorted), max_size=6))
def test_minutes_are_labelled_as_the_export_labels_them(pairs: list[list[float]]) -> None:
    """The rule of ``logad export`` for faults: the latest whose span meets the minute."""
    faults = spans(FAULT_SPAN, *((n, start, end) for n, (start, end) in enumerate(pairs)))
    starts = pl.Series("start", [T0 + n * MINUTE for n in range(30) if n % 7], dtype=SHOP_TIME)
    frame = pl.DataFrame({"start": starts}).with_columns(end=pl.col("start") + MINUTE)

    expected = with_fault_ids(frame, faults, "start", "end", end_excluded=True)

    assert labels(starts, MINUTE, faults, end=True).to_list() == expected["fault_id"].to_list()


# ---------------------------------------------------------------- the tables


def test_a_services_silence_counts_from_its_first_minute_on() -> None:
    """The detector has no row for a silent minute of a service its model does not know."""
    training = build_training(
        kept([*TEN[:4], window(1, "shop-search", {"built": 2}), window(3, "shop-search", {"x": 1})])
    )

    search = training.windows.filter(pl.col("service") == "shop-search")
    assert search.select("start", "end", "keys", "key_lines", "lines", "errors").rows() == [
        (T0 + MINUTE, T0 + 2 * MINUTE, ["built"], [2], 2, 0),
        (T0 + 2 * MINUTE, T0 + 3 * MINUTE, [], [], 0, 0),
        (T0 + 3 * MINUTE, T0 + 4 * MINUTE, ["x"], [1], 1, 0),
    ]
    assert training.windows.height == 4 + 3


def test_a_minutes_traces_end_within_it() -> None:
    training = build_training(kept(TEN, traces=[(2, [PAGE], 5), (2, [CREATED, FAILED], 1)]))

    assert training.traces.drop("fault_id", "incident_id", "normal").to_dicts() == [
        {
            "start": T0 + 2 * MINUTE,
            "end": T0 + 3 * MINUTE - timedelta(microseconds=1),
            "keys": sorted(keys),
            "length": len(keys),
            "errors": errors,
            "traces": n,
        }
        for keys, errors, n in (([PAGE], 0, 5), ([CREATED, FAILED], 1, 1))
    ]


def test_traces_of_a_minute_that_was_not_kept_are_left_out() -> None:
    training = build_training(kept([*TEN[:2], TEN[3]], traces=[(2, [PAGE], 5), (3, [PAGE], 1)]))

    assert training.traces["start"].to_list() == [T0 + 3 * MINUTE]


@pytest.mark.parametrize(
    "broken",
    [{"key_lines": [2]}, {"lines": 4}, {"keys": [CREATED, CREATED]}, {"requests": 9}],
    ids=["a count is missing", "they do not add up", "a key twice", "more requests than lines"],
)
def test_a_row_that_does_not_add_up_is_refused(broken: dict[str, Any]) -> None:
    row = window(0, ORDERS, {CREATED: 2, FAILED: 1})

    build_training(kept([row]))
    with pytest.raises(pandera.errors.SchemaErrors):
        build_training(kept([{**row, **broken}]))


# ---------------------------------------------------------------- as the trainers take them


def test_a_key_counted_is_the_key_repeated() -> None:
    """The window model's features are the same from either kind of table."""
    known = [CREATED, "never written"]
    rows = [{CREATED: 3, FAILED: 2, "new": 1}, {}, {FAILED: 1}, {CREATED: 1}]
    counted = pl.DataFrame([window(n, ORDERS, keys) for n, keys in enumerate(rows)],
                           schema=WINDOW_COLUMNS)  # fmt: skip
    repeated = counted.drop("key_lines").with_columns(
        pl.Series("keys", [list(Counter(k).elements()) for k in rows], dtype=pl.List(pl.String))
    )

    matrix = shop_windows.feature_matrix(counted, known)

    np.testing.assert_array_equal(matrix, shop_windows.feature_matrix(repeated, known))
    assert matrix[:, :4].tolist() == [[3, 0, 3, 6], [0, 0, 0, 0], [0, 0, 1, 1], [1, 0, 0, 1]]
    assert shop_windows.feature_matrix(counted.clear(), known).shape == (0, 11)


def test_minutes_that_are_not_normal_are_never_trained_on() -> None:
    twenty = [window(n, ORDERS, {CREATED: n + 1}) for n in range(20)]
    traces = [(n, [CREATED], 1) for n in range(20)]
    training = build_training(
        kept(twenty, traces, faults=[(1, 2, 2.5)], incidents=[("a", 5, 7), ("b", 17, 18)])
    )

    windows, _ = shop_windows.roles(training.windows, 0.75)
    paths, _ = shop_traces.roles(training.traces, training.windows, 0.75)

    out = {2, 5, 6, 17}
    skipped = [
        {n for n, role in enumerate(table["role"]) if role == shop_windows.SKIPPED}
        for table in (windows, paths)
    ]
    assert skipped == [out, out | {0, 19}]  # traces at the period's ends may be cut short


def test_the_trace_model_counts_every_trace_of_a_row() -> None:
    training = build_training(kept(TEN, traces=[(1, [PAGE], 5), (2, [CREATED], 6), (3, [PAGE], 2)]))

    lookup = shop_traces.Lookup.fit(shop_traces.with_patterns(training.traces))

    assert lookup.patterns == {(PAGE,): 7, (CREATED,): 6}


# ---------------------------------------------------------------- a real platform-db


def _execute(url: str, sql: str, *params: Any) -> None:
    with psycopg.connect(conninfo(url), autocommit=True) as connection:
        connection.execute(sql.encode(), params or None)


def _minute(n: int) -> TrainingMinute:
    """The storefront's pages every minute; from minute 3 on an order, which fails in 5."""
    start = T0 + n * MINUTE
    order = {CREATED: 1, **({FAILED: 1} if n == 5 else {})}
    wrote = {SF: {PAGE: n + 1}, **({ORDERS: order} if n >= 3 else {})}
    return TrainingMinute(
        start,
        tuple(
            TrainingWindow(
                service, start, start + MINUTE, keys, lines=sum(keys.values()),
                errors=keys.get(FAILED, 0), warnings=0, requests=0, server_errors=0,
                duration_p50_ms=None, duration_p95_ms=None, duration_max_ms=None,
            )
            for service, keys in wrote.items()
        ),
        (
            TrainingTraces(start, (PAGE,), traces=n + 1, errors=0),
            *([TrainingTraces(start, (FAILED, CREATED), 1, 1)] if n == 5 else []),
        ),
    )  # fmt: skip


def _incident(
    url: str, name: str, start: float, end: float, *, resolved: float | None, severity: str
) -> None:
    times = [T0 + m * MINUTE for m in (start, end, end, end)]
    _execute(
        url,
        "INSERT INTO incidents.incidents (incident_id, status, severity, started_at, last_end_at,"
        " detected_at, opened_at, resolved_at, services, silent_services, error_services, windows,"
        " traces, unseen, sample_traces) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,"
        " '{shop-orders}', '{}', '{}', 1, 0, '[]', '{}')",
        name,
        "open" if resolved is None else "resolved",
        severity,
        *times,
        None if resolved is None else T0 + resolved * MINUTE,
    )


@pytest.fixture(scope="module")
def platform_db(docker: None) -> Iterator[str]:
    """20 minutes kept, but for 11 and 12; a fault in minute 5; an incident from 6 to 8,
    resolved in 11; a minor one in 14; and one open since 16, whose last anomaly was in 17."""
    with database_container() as database:
        url = database.url
        for migrate in (migrate_chaos, migrate_detector, migrate_correlator):
            migrate(url)
        store = DetectorStore(url)
        try:
            store.save([], [], T0, [_minute(n) for n in range(20) if n not in (11, 12)])
        finally:
            store.close()
        _execute(
            url,
            "INSERT INTO chaos.faults (scenario, target, params, duration_s, requested_at,"
            " started_at, ended_at, status) VALUES ('db_outage', 'orders-db', '{}', 30, %s, %s,"
            " %s, 'ended')",
            T0 + 5 * MINUTE + 10 * S,
            T0 + 5 * MINUTE + 11 * S,
            T0 + 5 * MINUTE + 40 * S,
        )
        _incident(url, "over", 6, 9, resolved=11, severity="critical")
        _incident(url, "minor", 14, 15, resolved=15.5, severity="minor")
        _incident(url, "open", 16, 18, resolved=None, severity="major")
        yield url


def test_the_minutes_kept_are_read_with_what_happened_in_them(
    platform_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(training_data, "ROWS", 7)  # so every table comes in parts
    summary = export_training(platform_db, tmp_path, margin_s=30)

    windows = pl.read_parquet(tmp_path / "windows.parquet")
    traces = pl.read_parquet(tmp_path / "traces.parquet")
    validated(TRAINING_WINDOWS, windows)  # as written, so as read back
    validated(TRAINING_TRACES, traces)
    minutes = windows.filter(pl.col("service") == SF)
    labelled = {
        (row["start"] - T0) // MINUTE: (row["fault_id"], row["incident_id"])
        for row in minutes.iter_rows(named=True)
        if not row["normal"]
    }
    assert labelled == {
        5: (1, None),
        6: (1, "over"),  # its margin
        7: (None, "over"),
        8: (None, "over"),
        **dict.fromkeys((16, 17, 18, 19), (None, "open")),  # not over yet
    }
    assert minutes.filter("normal")["incident_id"].drop_nulls().to_list() == ["minor"]
    assert minutes["key_lines"].to_list() == [[n + 1] for n in range(20) if n not in (11, 12)]
    failed = windows.filter((pl.col("service") == ORDERS) & (pl.col("errors") > 0))
    assert failed.select("start", "keys", "key_lines").rows() == [
        (T0 + 5 * MINUTE, [FAILED, CREATED], [1, 1])
    ]
    assert traces.filter(pl.col("start") == T0 + 5 * MINUTE).select(
        "keys", "traces", "errors", "normal"
    ).rows() == [([PAGE], 6, 0, False), ([FAILED, CREATED], 1, 1, False)]

    assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8")) == summary
    assert summary == {
        "source": where(platform_db),
        "since": T0.isoformat(),
        "until": (T0 + 20 * MINUTE).isoformat(),
        "window_s": 60,
        "margin_s": 30,
        "incidents_are_normal": False,
        "minutes": 18,
        "normal": 10,
        "in_faults": 2,
        "in_incidents_only": 6,
        "traces": sum(n + 1 for n in range(20) if n not in (11, 12)) + 1,
        "patterns": 2,
        "patterns_normal": 1,
        "services": {
            ORDERS: {"minutes": 15, "silent": 0, "lines": 16},
            SF: {"minutes": 18, "silent": 0, "lines": 210 - 12 - 13},
        },
    }
    assert "platform-test" not in json.dumps(summary)


def test_only_the_period_asked_for_is_read(platform_db: str) -> None:
    data = read_training(platform_db, 30, since=T0 + 3.5 * MINUTE, until=T0 + 9 * MINUTE)

    assert (data.period.since, data.period.until) == (T0 + 4 * MINUTE, T0 + 9 * MINUTE)
    assert data.windows["start"].unique().len() == data.traces["start"].unique().len() == 5
    assert data.incidents["id"].to_list() == ["over"]
    nothing = read_training(platform_db, 30, since=T0 + 9 * MINUTE, until=T0 + 11 * MINUTE)
    assert (nothing.faults.height, nothing.incidents.height) == (0, 0)


def test_minutes_that_cannot_be_read_are_refused(platform_db: str, tmp_path: Path) -> None:
    with pytest.raises(ExportError, match="kept no minutes"):
        export_training(platform_db, tmp_path, since=T0 + 60 * MINUTE)
    _execute(platform_db, "CREATE DATABASE nothing")
    url = platform_db.rsplit("/", 1)[0] + "/nothing"
    with pytest.raises(ExportError, match="start the detector"):
        export_training(url, tmp_path)

    # The detector alone, without chaos or a correlator: nothing to leave out.
    migrate_detector(url)
    store = DetectorStore(url)
    store.save([], [], T0, [_minute(5)])
    assert export_training(url, tmp_path)["normal"] == 1

    half = TrainingMinute(
        T0 + 90 * S,
        (TrainingWindow(SF, T0 + 90 * S, T0 + 120 * S, {}, 0, 0, 0, 0, 0, None, None, None),),
        (),
    )
    store.save([], [], T0, [half])
    store.close()
    with pytest.raises(ExportError, match="2 different lengths"):
        export_training(url, tmp_path / "not")
    assert not (tmp_path / "not").exists()


def test_the_command_says_how_much_is_normal(
    platform_db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = ["training-data", "--database-url", platform_db, "--out-dir", str(tmp_path)]

    assert cli.main([*command, "--margin", "30"]) == 0
    assert '"normal": 10' in capsys.readouterr().out
    assert cli.main([*command, "--incidents-are-normal"]) == 1
    assert "needs --since" in capsys.readouterr().out
    since = T0.isoformat()
    assert cli.main([*command, "--margin", "30", "--incidents-are-normal", "--since", since]) == 0
    assert '"normal": 16' in capsys.readouterr().out
    assert cli.main([*command, "--since", "2030-01-01"]) == 1
    assert "nothing exported" in capsys.readouterr().out
