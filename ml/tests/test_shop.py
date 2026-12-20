"""Tests for the shop's dataset (logad.shop, logad export).

Most build the tables from lines made here; the last group reads a real Postgres,
migrated by log-ingestor and chaos-controller and filled through log-ingestor's own
Store, as platform-db is in the stack.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandera.errors
import polars as pl
import psycopg
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from chaos_controller.cli import migrate as migrate_chaos
from ingestor_testing import database_container
from log_ingestor.cli import migrate as migrate_logs
from log_ingestor.events import LogEvent
from log_ingestor.store import Store
from logad import cli
from logad.schemas import SHOP_EVENTS, SHOP_KEYS, SHOP_TRACES, SHOP_WINDOWS, validated
from logad.shop import (
    READ_COLUMNS,
    ExportError,
    Period,
    UnreachableError,
    build_dataset,
    build_traces,
    build_windows,
    conninfo,
    export_shop,
    faults_frame,
    where,
    with_fault_ids,
    with_keys,
)

T0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
FRONT, ORDERS, PAYMENTS = "shop-storefront", "shop-orders", "shop-payments"
NO_FAULTS = faults_frame([], T0, 120)
_ids = itertools.count(1)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def line(
    seconds: float,
    service: str = FRONT,
    template: str = "request completed",
    *,
    severity: str | None = "info",
    method: str | None = None,
    route: str | None = None,
    status: int | None = None,
    duration: float | None = None,
    trace: str | None = None,
) -> dict[str, Any]:
    """One line as read from platform-db (READ_COLUMNS)."""
    return {
        "time": at(seconds),
        "event_id": f"{next(_ids):032x}",
        "service": service,
        "severity": severity,
        "template_id": 1 + sum(template.encode()) % 50,
        "template": template,
        "method": method,
        "route": route,
        "status_code": status,
        "duration_ms": duration,
        "trace_id": trace,
    }


def request(
    seconds: float, service: str, route: str, status: int, *, duration: float = 10.0, **more: Any
) -> dict[str, Any]:
    severity = "error" if status >= 500 else "info"
    return line(
        seconds,
        service,
        severity=severity,
        method="GET",
        route=route,
        status=status,
        duration=duration,
        **more,
    )


def lines(*rows: dict[str, Any]) -> pl.DataFrame:
    return pl.DataFrame(list(rows), schema=READ_COLUMNS)


def trace(n: int) -> str:
    return f"{n:032x}"


def keyed(*rows: dict[str, Any]) -> pl.DataFrame:
    return with_keys(lines(*rows))


def fault(fault_id: int, start_s: float, end_s: float | None) -> tuple[Any, ...]:
    """A chaos.faults row (FAULT_COLUMNS)."""
    return (fault_id, "db_outage", "ended", None, at(start_s), None if end_s is None else at(end_s))


# ---------------------------------------------------------------- the period


def test_a_period_is_the_whole_windows_inside_the_times_given() -> None:
    period = Period.aligned(at(1), at(299.5), 60)
    assert (period.since, period.until) == (at(60), at(240))


def test_times_on_a_window_edge_stay_where_they_are() -> None:
    period = Period.aligned(at(0), at(120), 60)
    assert (period.since, period.until, period.every) == (at(0), at(120), "60s")


def test_windows_line_up_with_the_clock_whatever_the_start() -> None:
    # Two exports of overlapping periods share their windows' edges.
    assert Period.aligned(at(-1), at(400), 300).since == at(0)


@pytest.mark.parametrize(
    ("since", "until", "window", "error"),
    [
        (at(10), at(100), 60, "no whole 60 s window"),
        (at(100), at(0), 60, "no whole 60 s window"),
        (at(0), at(60), 0, "at least 1 s"),
        (datetime(2026, 12, 16), at(60), 60, "no time zone"),
    ],
)
def test_a_period_without_a_whole_window_is_refused(
    since: datetime, until: datetime, window: int, error: str
) -> None:
    with pytest.raises(ExportError, match=error):
        Period.aligned(since, until, window)


# ---------------------------------------------------------------- keys


def test_a_request_line_is_keyed_by_its_method_route_and_status() -> None:
    rows = keyed(
        request(0, ORDERS, "/orders", 503),
        line(1, ORDERS, "order created"),
        line(2, PAYMENTS, "not json", severity=None),
        line(3, FRONT, route="/odd"),
    )
    assert rows.get_column("key").to_list() == [
        "shop-orders | error | request completed | GET /orders 503",
        "shop-orders | info | order created",
        "shop-payments | - | not json",
        "shop-storefront | info | request completed | - /odd -",
    ]


def test_the_same_template_in_two_services_is_two_keys() -> None:
    rows = keyed(request(0, FRONT, "/healthz", 200), request(1, ORDERS, "/healthz", 200))
    assert rows.get_column("key").n_unique() == 2


# ---------------------------------------------------------------- fault labels


def test_a_fault_labels_from_its_request_to_the_margin_after_its_end() -> None:
    faults = faults_frame([fault(7, 10, 20)], at(600), 30)
    rows = with_fault_ids(keyed(*(line(s) for s in (9, 10, 15, 50, 51))), faults, "time", "time")
    assert rows.get_column("fault_id").to_list() == [None, 7, 7, 7, None]


def test_a_fault_still_running_labels_to_the_end_of_the_period_and_its_margin() -> None:
    faults = faults_frame([fault(1, 10, None)], at(100), 30)
    assert faults.get_column("end").to_list() == [at(130)]


def test_where_spans_overlap_the_latest_fault_wins() -> None:
    # Fault 1 runs 0-35 s, fault 2 60-70 s; each span runs 120 s past its end.
    faults = faults_frame([fault(2, 60, 70), fault(1, 0, 35)], at(600), 120)
    rows = with_fault_ids(
        keyed(line(20), line(40), line(65), line(100), line(180)), faults, "time", "time"
    )
    # 65 s: fault 2 is running, inside fault 1's margin; 100 s: both margins, 2 ended last.
    assert rows.get_column("fault_id").to_list() == [1, 1, 2, 2, 2]


def test_a_window_ending_when_a_fault_starts_is_not_labelled() -> None:
    faults = faults_frame([fault(1, 60, 70)], at(600), 0)
    windows = pl.DataFrame({"start": [at(0), at(60)], "end": [at(60), at(120)]})
    assert with_fault_ids(windows, faults, "start", "end", end_excluded=True).get_column(
        "fault_id"
    ).to_list() == [None, 1]
    # A trace's end is its last line, which is included.
    assert with_fault_ids(windows, faults, "start", "end").get_column("fault_id").to_list() == [
        1,
        1,
    ]


def test_without_faults_nothing_is_labelled() -> None:
    rows = with_fault_ids(keyed(line(0)), NO_FAULTS, "time", "time")
    assert rows.get_column("fault_id").dtype == pl.Int64
    assert rows.get_column("fault_id").to_list() == [None]


# ---------------------------------------------------------------- traces


def test_a_trace_is_its_keys_in_time_order_across_services() -> None:
    events = keyed(
        line(5, FRONT, "order placed", trace=trace(1)),
        line(1, FRONT, "checkout started", trace=trace(1)),
        request(3, PAYMENTS, "/payments/authorize", 201, trace=trace(1)),
        line(2, ORDERS, "order created", trace=trace(1)),
        line(4, ORDERS, "database error", severity="error", trace=trace(1)),
        line(0, FRONT, "storefront started"),
    )
    traces = build_traces(events)
    assert traces.height == 1
    row = traces.row(0, named=True)
    assert row["keys"] == [
        "shop-storefront | info | checkout started",
        "shop-orders | info | order created",
        "shop-payments | info | request completed | GET /payments/authorize 201",
        "shop-orders | error | database error",
        "shop-storefront | info | order placed",
    ]
    assert row["services"] == [FRONT, ORDERS, PAYMENTS]
    assert (row["start"], row["end"], row["length"], row["errors"]) == (at(1), at(5), 5, 1)


def test_traces_come_in_the_order_they_started() -> None:
    events = keyed(line(9, trace=trace(1)), line(2, trace=trace(2)), line(1, trace=trace(1)))
    assert build_traces(events).get_column("trace_id").to_list() == [trace(1), trace(2)]


# ---------------------------------------------------------------- windows


def test_a_silent_service_keeps_its_empty_window() -> None:
    events = keyed(line(0, FRONT), line(1, ORDERS), line(61, FRONT))
    windows, idle = build_windows(events, Period.aligned(at(0), at(120), 60))
    assert idle == 0
    silent = windows.filter(pl.col("lines") == 0).row(0, named=True)
    assert (silent["service"], silent["start"], silent["end"]) == (ORDERS, at(60), at(120))
    assert silent["keys"] == []
    assert silent["errors"] == silent["requests"] == 0
    assert silent["duration_p95_ms"] is None


def test_a_window_in_which_no_service_wrote_is_left_out_and_counted() -> None:
    events = keyed(line(0, FRONT), line(5, ORDERS), line(130, ORDERS))
    windows, idle = build_windows(events, Period.aligned(at(0), at(180), 60))
    assert idle == 1
    assert windows.get_column("start").unique().sort().to_list() == [at(0), at(120)]
    assert windows.height == 4  # both services in each kept window


def test_a_window_counts_its_lines_and_times_only_its_requests() -> None:
    events = keyed(
        request(0, FRONT, "/products", 200, duration=10),
        request(1, FRONT, "/products", 200, duration=20),
        request(2, FRONT, "/checkout", 502, duration=1000),
        line(3, FRONT, "checkout failed", severity="error"),
        line(4, FRONT, "payment declined", severity="warn"),
        line(59.999, FRONT, "item added to cart"),
    )
    windows, _ = build_windows(events, Period.aligned(at(0), at(60), 60))
    row = windows.row(0, named=True)
    assert (row["lines"], row["requests"], row["server_errors"]) == (6, 3, 1)
    assert (row["errors"], row["warnings"]) == (2, 1)
    assert (row["duration_p50_ms"], row["duration_max_ms"]) == (20, 1000)
    assert row["keys"][-1] == "shop-storefront | info | item added to cart"


def test_lines_outside_the_period_are_not_windowed() -> None:
    events = keyed(line(-1), line(0), line(60))
    windows, _ = build_windows(events, Period.aligned(at(0), at(60), 60))
    assert windows.get_column("lines").to_list() == [1]


# ---------------------------------------------------------------- every line once


@st.composite
def shop_lines(draw: st.DrawFn) -> pl.DataFrame:
    rows = draw(
        st.lists(
            st.tuples(
                st.integers(0, 5 * 60_000 - 1),  # milliseconds into a 5-window period
                st.sampled_from([FRONT, ORDERS, PAYMENTS]),
                st.sampled_from(["info", "warn", "error", None]),
                st.one_of(st.none(), st.integers(1, 6)),  # trace
                st.one_of(st.none(), st.sampled_from([200, 404, 503])),  # request?
            ),
            min_size=1,
            max_size=60,
        )
    )
    return lines(
        *(
            line(
                ms / 1000,
                service,
                severity=severity,
                route=None if status is None else "/r",
                status=status,
                duration=None if status is None else 5.0,
                trace=None if n is None else trace(n),
            )
            for ms, service, severity, n, status in rows
        )
    )


@settings(max_examples=60, deadline=None)
@given(read=shop_lines())
def test_every_line_is_in_one_window_and_at_most_one_trace(read: pl.DataFrame) -> None:
    period = Period.aligned(at(0), at(300), 60)
    dataset = build_dataset(read, NO_FAULTS, period)
    events, windows = dataset.events, dataset.windows
    assert windows.get_column("lines").sum() == events.height
    assert sorted(windows.get_column("keys").explode().drop_nulls().to_list()) == sorted(
        events.get_column("key").to_list()
    )
    traced = events.filter(pl.col("trace_id").is_not_null())
    assert dataset.traces.get_column("length").sum() == traced.height
    starts = windows.get_column("start").n_unique()
    assert starts + dataset.idle_windows == 5
    assert windows.height == starts * events.get_column("service").n_unique()
    assert (windows.group_by("start").agg(pl.col("lines").sum()).get_column("lines") > 0).all()


# ---------------------------------------------------------------- the dataset


def test_nothing_to_export_is_an_error() -> None:
    with pytest.raises(ExportError, match="no log lines"):
        build_dataset(lines(), NO_FAULTS, Period.aligned(at(0), at(60), 60))


def test_the_contracts_reject_tables_that_do_not_add_up() -> None:
    dataset = build_dataset(
        lines(line(0, trace=trace(1)), line(1, trace=trace(1))),
        NO_FAULTS,
        Period.aligned(at(0), at(60), 60),
    )
    breaks = [
        (SHOP_TRACES, dataset.traces.with_columns(length=pl.lit(3, pl.UInt32))),
        (SHOP_WINDOWS, dataset.windows.with_columns(lines=pl.lit(5, pl.UInt32))),
        (SHOP_WINDOWS, pl.concat([dataset.windows, dataset.windows])),
        (SHOP_EVENTS, dataset.events.with_columns(severity=pl.lit("loud"))),
        (SHOP_KEYS, pl.concat([dataset.keys, dataset.keys])),
    ]
    for schema, broken in breaks:
        with pytest.raises(pandera.errors.SchemaErrors):
            validated(schema, broken)


# ---------------------------------------------------------------- reaching platform-db


def test_a_database_url_loses_its_driver_and_never_shows_its_password() -> None:
    url = "postgresql+psycopg://platform:s3cret@db.local:5434/platform"
    assert conninfo(url) == "postgresql://platform:s3cret@db.local:5434/platform"
    assert where(url) == "db.local:5434/platform"
    assert where("postgresql://u:p@host/db") == "host:5432/db"


def test_an_unreachable_database_says_how_to_start_it(tmp_path: Path) -> None:
    with pytest.raises(UnreachableError, match="task up PROFILES=pipeline") as caught:
        export_shop("postgresql://platform:s3cret@127.0.0.1:1/platform", tmp_path / "out")
    assert "s3cret" not in str(caught.value)
    assert not (tmp_path / "out").exists()


def test_the_cli_takes_times_without_a_zone_as_utc() -> None:
    assert cli._moment("2026-12-16T10:00") == T0
    assert cli._moment("2026-12-16T15:30+05:30") == T0


def test_the_cli_refuses_until_with_a_campaign(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["export", "--campaign", "1", "--until", "2026-12-16T10:00"]) == 1
    assert "--until goes with --since" in capsys.readouterr().out


def test_the_cli_reports_an_unreachable_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    url = "postgresql://platform:x@127.0.0.1:1/platform"
    assert cli.main(["export", "--database-url", url, "--out-dir", str(tmp_path)]) == 1
    assert "nothing exported: platform-db at 127.0.0.1:1/platform" in capsys.readouterr().out


# ---------------------------------------------------------------- a real platform-db

MIDNIGHT = datetime(2026, 12, 16, tzinfo=UTC)
START = MIDNIGHT - timedelta(minutes=2)  # the lines cross midnight: two partitions
TEMPLATES = {"request completed": 1, "order created": 2, "database error": 3}


def stored(minute: float, service: str, message: str, **fields: Any) -> LogEvent:
    """A line as log-ingestor stores it: OTLP made every number a float (ADR 0024)."""
    when = START + timedelta(minutes=minute)
    nanos = (when - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1) * 1000
    severity = fields.pop("severity", "info")
    trace_id = fields.pop("trace", None)
    attributes = {k: float(v) if isinstance(v, int) else v for k, v in fields.items()}
    content = json.dumps([service, nanos, message, attributes], sort_keys=True)
    return LogEvent(
        event_id=hashlib.sha256(content.encode()).hexdigest()[:32],
        time_unix_nano=nanos,
        service=service,
        severity=severity,
        message=message,
        attributes=attributes,
        trace_id=trace_id,
        span_id=None,
        stream="stdout",
    )


SHOP_DAY = [
    stored(0.1, FRONT, "request completed", method="GET", route="/products", status_code=200,
           duration_ms=12.5, trace=trace(1)),
    stored(0.2, ORDERS, "order created", trace=trace(2)),
    stored(0.3, ORDERS, "request completed", method="POST", route="/orders", status_code=201,
           duration_ms=40, trace=trace(2)),
    stored(1.1, FRONT, "request completed", method="GET", route="/products", status_code="oops",
           duration_ms="slow"),
    stored(1.2, PAYMENTS, "request completed", method="GET", route="/healthz", status_code=200,
           duration_ms=1),
    stored(2.2, ORDERS, "database error", severity="error"),
    stored(2.3, ORDERS, "request completed", severity="error", method="POST", route="/orders",
           status_code=503, duration_ms=5000),
    # minute 3: nothing at all (the laptop slept)
    stored(4.5, FRONT, "request completed", method="GET", route="/products", status_code=200,
           duration_ms=8),
]  # fmt: skip


def _execute(url: str, sql: str, *params: Any) -> tuple[Any, ...] | None:
    """Runs one statement on its own (CREATE DATABASE takes no transaction)."""
    with psycopg.connect(conninfo(url), autocommit=True) as connection:
        cursor = connection.execute(sql.encode(), params or None)
        return cursor.fetchone() if cursor.description else None


def _fill(url: str, events: list[LogEvent]) -> None:
    store = Store(url)
    try:
        store.save_batch(
            [(event, TEMPLATES[event.message]) for event in events],
            {number: text for text, number in TEMPLATES.items()},
            None,
        )
    finally:
        store.close()


def _campaign(url: str, minutes: tuple[float, float | None]) -> int:
    start, end = (None if m is None else START + timedelta(minutes=m) for m in minutes)
    row = _execute(
        url,
        "INSERT INTO chaos.campaigns (seed, scenarios, gap_min_s, gap_max_s, plan, started_at,"
        " planned_end, ended_at, status) VALUES (1, '[]', 1, 2, '[]', %s, %s, %s, %s)"
        " RETURNING id",
        start,
        start,
        end,
        "running" if end is None else "ended",
    )
    assert row is not None
    return int(row[0])


@pytest.fixture(scope="module")
def platform_db(docker: None) -> Iterator[str]:
    """platform-db as the stack has it: log-ingestor's tables, chaos-controller's schema,
    the lines above, a campaign with one fault (db_outage, 00:00:10 to 00:00:40)."""
    with database_container() as database:
        url = database.url
        migrate_chaos(url)
        _fill(url, SHOP_DAY)
        campaign = _campaign(url, (0.5, 4.5))
        _execute(
            url,
            "INSERT INTO chaos.faults (scenario, target, params, duration_s, requested_at,"
            " started_at, ended_at, status, campaign_id) VALUES ('db_outage', 'orders-db',"
            " '{}', 30, %s, %s, %s, 'ended', %s)",
            MIDNIGHT + timedelta(seconds=10),
            MIDNIGHT + timedelta(seconds=11),
            MIDNIGHT + timedelta(seconds=40),
            campaign,
        )
        yield url


def read_back(out: Path) -> dict[str, pl.DataFrame]:
    return {name: pl.read_parquet(out / f"{name}.parquet") for name in SCHEMAS}


SCHEMAS = {"events": SHOP_EVENTS, "traces": SHOP_TRACES, "windows": SHOP_WINDOWS, "keys": SHOP_KEYS}


def test_an_export_reads_every_line_of_the_period(platform_db: str, tmp_path: Path) -> None:
    summary = export_shop(
        platform_db, tmp_path, since=START, until=START + timedelta(minutes=5), margin_s=30
    )
    tables = read_back(tmp_path)
    for name, schema in SCHEMAS.items():
        validated(schema, tables[name])  # as written, so as read back
    assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8")) == summary
    assert summary["source"] == where(platform_db)
    assert "platform-test" not in json.dumps(summary)
    assert (summary["events"], summary["traces"], summary["keys"]) == (8, 2, 7)
    assert (summary["windows"], summary["idle_windows_left_out"]) == (12, 1)
    assert summary["services"][PAYMENTS] == {"lines": 1, "windows": 4, "silent_windows": 3}

    events = tables["events"]
    assert events.get_column("time").min() == START + timedelta(minutes=0.1)
    assert events.get_column("time").dt.date().n_unique() == 2  # both partitions
    odd = events.filter(pl.col("status_code").is_null() & pl.col("route").is_not_null())
    assert odd.select("key", "duration_ms").row(0) == (
        "shop-storefront | info | request completed | GET /products -",
        None,
    )
    keys = tables["traces"].filter(pl.col("trace_id") == trace(2)).get_column("keys").to_list()
    assert keys == [
        [
            "shop-orders | info | order created",
            "shop-orders | info | request completed | POST /orders 201",
        ]
    ]


def test_an_export_labels_what_the_fault_and_its_margin_cover(
    platform_db: str, tmp_path: Path
) -> None:
    summary = export_shop(
        platform_db, tmp_path, since=START, until=START + timedelta(minutes=5), margin_s=30
    )
    assert [(f["id"], f["scenario"], f["status"]) for f in summary["faults"]] == [
        (1, "db_outage", "ended")
    ]
    assert summary["faults"][0]["requested_at"] == (MIDNIGHT + timedelta(seconds=10)).isoformat()
    windows = read_back(tmp_path)["windows"]
    labelled = windows.filter(pl.col("fault_id").is_not_null())
    # 00:00 (the outage) and 00:01 (its margin, to 00:01:10) are windows; 00:01 is idle.
    assert labelled.get_column("start").unique().to_list() == [MIDNIGHT]
    assert summary["labelled"] == {"events": 2, "traces": 0, "windows": 3}
    orders = windows.filter((pl.col("service") == ORDERS) & (pl.col("start") == MIDNIGHT))
    assert orders.select("server_errors", "errors", "duration_max_ms").row(0) == (1, 2, 5000.0)


def test_an_export_reads_everything_stored_by_default(platform_db: str, tmp_path: Path) -> None:
    summary = export_shop(platform_db, tmp_path)
    # Whole windows only: the first line's minute and the last line's are partial, so cut.
    assert (summary["since"], summary["until"]) == (
        (START + timedelta(minutes=1)).isoformat(),
        (START + timedelta(minutes=4)).isoformat(),
    )
    assert summary["events"] == 4


def test_a_campaign_exports_its_own_period(platform_db: str, tmp_path: Path) -> None:
    summary = export_shop(platform_db, tmp_path, campaign=1)
    assert (summary["campaign"], summary["since"], summary["until"]) == (
        1,
        (START + timedelta(minutes=1)).isoformat(),
        (START + timedelta(minutes=4)).isoformat(),
    )


def test_a_campaign_still_running_or_unknown_is_refused(platform_db: str, tmp_path: Path) -> None:
    running = _campaign(platform_db, (5, None))
    with pytest.raises(ExportError, match=f"campaign {running} is still running"):
        export_shop(platform_db, tmp_path, campaign=running)
    with pytest.raises(ExportError, match="no campaign 999"):
        export_shop(platform_db, tmp_path, campaign=999)
    with pytest.raises(ExportError, match="no log lines"):
        export_shop(platform_db, tmp_path, since=START - timedelta(hours=1), until=START)
    assert not tmp_path.joinpath("events.parquet").exists()


def test_a_platform_db_without_chaos_has_no_faults(platform_db: str, tmp_path: Path) -> None:
    _execute(platform_db, "CREATE DATABASE no_chaos")
    url = platform_db.rsplit("/", 1)[0] + "/no_chaos"
    migrate_logs(url)
    _fill(url, SHOP_DAY[:3])
    summary = export_shop(url, tmp_path, since=START, until=START + timedelta(minutes=1))
    assert (summary["events"], summary["faults"]) == (3, [])
    assert summary["labelled"] == {"events": 0, "traces": 0, "windows": 0}
    with pytest.raises(ExportError, match="no chaos schema"):
        export_shop(url, tmp_path, campaign=1)


def test_the_cli_writes_a_campaign_to_its_own_folder(
    platform_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["export", "--campaign", "1", "--database-url", platform_db]) == 0
    written = tmp_path / "data" / "processed" / "shop" / "campaign-1"
    assert sorted(p.name for p in written.iterdir()) == [
        "events.parquet",
        "keys.parquet",
        "summary.json",
        "traces.parquet",
        "windows.parquet",
    ]
