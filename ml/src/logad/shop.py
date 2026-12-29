"""The shop's own dataset, read from platform-db (task 5.2, ADR 0032).

log-ingestor stores every line the shop writes, with its template (``log_events``,
``log_templates``). :func:`export_shop` reads a stretch of time and writes what the live
models learn from (task 5.3):

================  ==============================  =======================================
File              One row per                     For
================  ==============================  =======================================
traces.parquet    trace (one request, end to end)  the sequence model: its keys, in order
windows.parquet   service and window (a minute)    the window model, one per service
events.parquet    log line                         building the two above another way
keys.parquet      key                              the vocabulary, with each key's count
summary.json      export                           what was read, and what was labelled
================  ==============================  =======================================

A **key** names what a line says happened: its service, level and template, and for a
request also its method, route and status code. The shop's messages are fixed texts
(ADR 0014), so "request completed" is one template in every service at every level; the
key tells a storefront 200 from an orders 503.

Each row is labelled with the fault it overlaps, if any (``chaos.faults``, ADR 0030):
from the moment the fault was asked for until ``margin_s`` after it ended, since a
restart or a backlog outlasts the fault itself. A baseline keeps the rows without one;
an evaluation (task 5.6) uses the labels.

A window in which no service wrote anything is left out: the stack or the pipeline was
not running then (a laptop asleep), which says nothing about the shop. A window in
which only some services are silent is kept: that is what a crash looks like.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import polars as pl

from logad.files import write_json
from logad.schemas import (
    SHOP_EVENTS,
    SHOP_KEYS,
    SHOP_TIME,
    SHOP_TRACES,
    SHOP_WINDOWS,
    validated,
)

if TYPE_CHECKING:
    import psycopg

log = logging.getLogger(__name__)

#: The laptop's platform-db, as Compose publishes it (the password is the local default).
DEFAULT_DATABASE_URL = "postgresql://platform:platform-local@127.0.0.1:5434/platform"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
ERROR_LEVELS = ("error", "fatal")
#: What is counted in a window, besides its keys.
COUNTS = ("lines", "errors", "warnings", "requests", "server_errors")

#: The lines' columns as read from platform-db, before keys and labels.
READ_COLUMNS: dict[str, pl.DataType] = {
    "time": SHOP_TIME,
    "event_id": pl.String(),
    "service": pl.String(),
    "severity": pl.String(),
    "template_id": pl.UInt32(),
    "template": pl.String(),
    "method": pl.String(),
    "route": pl.String(),
    "status_code": pl.Int32(),
    "duration_ms": pl.Float64(),
    "trace_id": pl.String(),
}

# A field of the wrong JSON type (a text status code, say) reads as null, not as an error.
EVENTS_SQL = """
SELECT e.time, e.event_id, e.service, e.severity, e.template_id, t.template,
       CASE WHEN jsonb_typeof(e.attributes->'method') = 'string'
            THEN e.attributes->>'method' END,
       CASE WHEN jsonb_typeof(e.attributes->'route') = 'string'
            THEN e.attributes->>'route' END,
       CASE WHEN jsonb_typeof(e.attributes->'status_code') = 'number'
            THEN round((e.attributes->>'status_code')::numeric)::int END,
       CASE WHEN jsonb_typeof(e.attributes->'duration_ms') = 'number'
            THEN (e.attributes->>'duration_ms')::float8 END,
       e.trace_id
FROM log_events e JOIN log_templates t USING (template_id)
WHERE e.time >= %(since)s AND e.time < %(until)s
ORDER BY e.time, e.service, e.event_id
"""

FAULTS_SQL = """
SELECT id, scenario, status, campaign_id, requested_at, ended_at FROM chaos.faults
WHERE requested_at < %(until)s
  AND coalesce(ended_at, %(until)s) + make_interval(secs => %(margin_s)s) > %(since)s
ORDER BY requested_at, id
"""


class ExportError(ValueError):
    """Nothing to export, or a period that makes no sense."""


class UnreachableError(ConnectionError):
    """platform-db did not answer."""


@dataclass(frozen=True)
class Period:
    """Whole windows: from `since` (included) to `until` (excluded), both on a window edge."""

    since: datetime
    until: datetime
    window_s: int

    @classmethod
    def aligned(cls, since: datetime, until: datetime, window_s: int) -> Period:
        """The whole windows inside [since, until): the start rounds up, the end down."""
        if window_s < 1:
            raise ExportError("a window lasts at least 1 s")
        step = window_s * 1_000_000
        first = -(-_micros(since) // step) * step
        last = _micros(until) // step * step
        if last <= first:
            raise ExportError(
                f"no whole {window_s} s window between {since.isoformat()} and {until.isoformat()}"
            )
        return cls(_at(first), _at(last), window_s)

    @property
    def every(self) -> str:
        return f"{self.window_s}s"


def _micros(moment: datetime) -> int:
    if moment.tzinfo is None:
        raise ExportError(f"{moment.isoformat()} has no time zone")
    return (moment - EPOCH) // timedelta(microseconds=1)


def _at(micros: int) -> datetime:
    return EPOCH + timedelta(microseconds=micros)


# ---------------------------------------------------------------- building the tables


def with_keys(events: pl.DataFrame) -> pl.DataFrame:
    """Adds `key`: "service | level | template", and for a request " | method route code"."""
    line = pl.concat_str(
        [pl.col("service"), pl.col("severity").fill_null("-"), pl.col("template")],
        separator=" | ",
    )
    request = pl.concat_str(
        [
            pl.col("method").fill_null("-"),
            pl.col("route"),
            pl.col("status_code").cast(pl.String).fill_null("-"),
        ],
        separator=" ",
    )
    return events.with_columns(
        key=pl.when(pl.col("route").is_not_null())
        .then(pl.concat_str([line, request], separator=" | "))
        .otherwise(line)
    )


def with_fault_ids(
    frame: pl.DataFrame, faults: pl.DataFrame, start: str, end: str, *, end_excluded: bool = False
) -> pl.DataFrame:
    """Adds `fault_id`: the latest fault whose span (`faults`: id, start, end) overlaps
    the row's [start, end], or [start, end) with `end_excluded`; null if none does.

    Faults run one at a time (ADR 0030), so where spans overlap, the latest is the fault
    running then, or else the one that ended last: the likelier cause."""
    label: pl.Expr = pl.lit(None, dtype=pl.Int64)
    # Earliest first, so that the latest fault's test ends up outermost and wins.
    for fault in faults.sort("start", "id").iter_rows(named=True):
        reaches = pl.col(end) > fault["start"] if end_excluded else pl.col(end) >= fault["start"]
        overlaps = (pl.col(start) <= fault["end"]) & reaches
        label = pl.when(overlaps).then(pl.lit(fault["id"], dtype=pl.Int64)).otherwise(label)
    return frame.with_columns(fault_id=label)


def build_traces(events: pl.DataFrame) -> pl.DataFrame:
    """One row per trace: its keys in time order, and the services it went through."""
    return (
        events.filter(pl.col("trace_id").is_not_null())
        .sort("time", "service", "event_id")
        .group_by("trace_id", maintain_order=True)
        .agg(
            start=pl.col("time").min(),
            end=pl.col("time").max(),
            services=pl.col("service").unique(maintain_order=True),
            keys=pl.col("key"),
            length=pl.len().cast(pl.UInt32),
            errors=pl.col("severity").is_in(ERROR_LEVELS).sum().cast(pl.UInt32),
        )
        .sort("start", "trace_id")
    )


def build_windows(events: pl.DataFrame, period: Period) -> tuple[pl.DataFrame, int]:
    """One row per service and window of the period, empty ones included, except the
    windows in which no service wrote anything. Returns them, and how many were left out."""
    starts = pl.datetime_range(
        period.since,
        period.until,
        period.every,
        closed="left",
        eager=True,
        time_unit="us",
        time_zone="UTC",
    )
    services = events.get_column("service").unique().sort()
    grid = pl.DataFrame({"start": starts}).join(pl.DataFrame({"service": services}), how="cross")
    request = pl.col("route").is_not_null()
    duration = pl.col("duration_ms").filter(request)
    filled = (
        events.sort("time", "service", "event_id")
        .group_by("service", pl.col("time").dt.truncate(period.every).alias("start"))
        .agg(
            keys=pl.col("key"),
            lines=pl.len().cast(pl.UInt32),
            errors=pl.col("severity").is_in(ERROR_LEVELS).sum().cast(pl.UInt32),
            warnings=(pl.col("severity") == "warn").sum().cast(pl.UInt32),
            requests=request.sum().cast(pl.UInt32),
            server_errors=(request & (pl.col("status_code") >= 500)).sum().cast(pl.UInt32),
            duration_p50_ms=duration.median(),
            duration_p95_ms=duration.quantile(0.95, "linear"),
            duration_max_ms=duration.max(),
        )
    )
    windows = (
        grid.join(filled, on=["start", "service"], how="left")
        .with_columns(
            pl.col("keys").fill_null(pl.lit([], dtype=pl.List(pl.String))),
            *(pl.col(name).fill_null(0) for name in COUNTS),
            end=pl.col("start").dt.offset_by(period.every),
        )
        .select("service", "start", "end", "keys", *COUNTS, pl.selectors.starts_with("duration_"))
    )
    active = pl.col("lines").sum().over("start") > 0
    kept = windows.filter(active).sort("start", "service")
    idle = (windows.height - kept.height) // max(services.len(), 1)
    return kept, idle


def build_keys(events: pl.DataFrame) -> pl.DataFrame:
    """The vocabulary: each key with what it is made of and how often it came."""
    parts = ["service", "severity", "template", "method", "route", "status_code"]
    return (
        events.group_by("key")
        .agg(*(pl.col(part).first() for part in parts), lines=pl.len().cast(pl.UInt32))
        .sort(["lines", "key"], descending=[True, False])
    )


@dataclass(frozen=True)
class Dataset:
    events: pl.DataFrame
    traces: pl.DataFrame
    windows: pl.DataFrame
    keys: pl.DataFrame
    idle_windows: int


def build_dataset(lines: pl.DataFrame, faults: pl.DataFrame, period: Period) -> Dataset:
    """Every table from the lines read (READ_COLUMNS) and the faults' labelled spans."""
    if lines.is_empty():
        raise ExportError(
            f"no log lines between {period.since.isoformat()} and {period.until.isoformat()}"
        )
    events = with_fault_ids(with_keys(lines), faults, "time", "time")
    traces = with_fault_ids(build_traces(events), faults, "start", "end")
    windows, idle = build_windows(events, period)
    windows = with_fault_ids(windows, faults, "start", "end", end_excluded=True)
    return Dataset(
        events=validated(SHOP_EVENTS, events),
        traces=validated(SHOP_TRACES, traces),
        windows=validated(SHOP_WINDOWS, windows),
        keys=validated(SHOP_KEYS, build_keys(events)),
        idle_windows=idle,
    )


# ---------------------------------------------------------------- platform-db


def conninfo(database_url: str) -> str:
    """A URL libpq takes: SQLAlchemy's "postgresql+psycopg://" loses its driver part."""
    scheme, _, rest = database_url.partition("://")
    return f"{scheme.split('+')[0]}://{rest}"


def where(database_url: str) -> str:
    """host:port/database, without the user or the password (for logs and the summary)."""
    url = urlsplit(conninfo(database_url))
    return f"{url.hostname}:{url.port or 5432}{url.path}"


def connect(database_url: str) -> psycopg.Connection[Any]:
    """platform-db, with every time in UTC; UnreachableError if it does not answer. Needs the
    `platform` extra (psycopg)."""
    import psycopg  # only the commands that read platform-db need it

    try:
        return psycopg.connect(
            conninfo(database_url), connect_timeout=10, options="-c timezone=UTC"
        )
    except psycopg.OperationalError as error:
        raise UnreachableError(
            f"platform-db at {where(database_url)} is not answering; start it with"
            f" `task up PROFILES=pipeline` ({str(error).strip()})"
        ) from error


def has_table(connection: psycopg.Connection[Any], table: str) -> bool:
    """Whether platform-db has `table` ("schema.name"): each service makes its own."""
    found = connection.execute("SELECT to_regclass(%s) IS NOT NULL", (table,)).fetchone()
    return bool(found and found[0])


#: chaos.faults' columns as read (FAULTS_SQL).
FAULT_COLUMNS: dict[str, pl.DataType] = {
    "id": pl.Int64(),
    "scenario": pl.String(),
    "status": pl.String(),
    "campaign_id": pl.Int64(),
    "requested_at": SHOP_TIME,
    "ended_at": SHOP_TIME,
}


def faults_frame(rows: list[tuple[Any, ...]], until: datetime, margin_s: int) -> pl.DataFrame:
    """The faults read (FAULT_COLUMNS) with the span each one labels, `start` to `end`:
    from the request to `margin_s` after the end, or after `until` if it has not ended."""
    return pl.DataFrame(rows, schema=FAULT_COLUMNS, orient="row").with_columns(
        start=pl.col("requested_at"),
        end=pl.col("ended_at").fill_null(until).dt.offset_by(f"{margin_s}s"),
    )


def read_faults(
    connection: psycopg.Connection[Any], period: Period, margin_s: int
) -> list[tuple[Any, ...]]:
    """The faults that label the period (FAULT_COLUMNS); none where chaos never ran."""
    if not has_table(connection, "chaos.faults"):
        return []
    bounds = {"since": period.since, "until": period.until, "margin_s": margin_s}
    return connection.execute(FAULTS_SQL, bounds).fetchall()


@dataclass(frozen=True)
class Read:
    period: Period
    lines: pl.DataFrame
    faults: pl.DataFrame
    campaign: int | None


def read_platform_db(
    database_url: str,
    window_s: int,
    margin_s: int,
    since: datetime | None = None,
    until: datetime | None = None,
    campaign: int | None = None,
) -> Read:
    """The lines and faults of the period: [since, until), a campaign's, or by default
    everything stored. Needs the `platform` extra (psycopg)."""
    with connect(database_url) as connection:
        if campaign is not None:
            if not has_table(connection, "chaos.campaigns"):
                raise ExportError("platform-db has no chaos schema, so no campaigns")
            found = connection.execute(
                "SELECT started_at, ended_at FROM chaos.campaigns WHERE id = %s", (campaign,)
            ).fetchone()
            if found is None:
                raise ExportError(f"no campaign {campaign}")
            if found[1] is None:
                raise ExportError(f"campaign {campaign} is still running")
            since, until = found
        if since is None or until is None:
            stored = connection.execute("SELECT min(time), max(time) FROM log_events").fetchone()
            if stored is None or stored[0] is None:
                raise ExportError("platform-db holds no log lines")
            since = since or stored[0]
            until = until or stored[1]
        period = Period.aligned(since, until, window_s)
        bounds = {"since": period.since, "until": period.until}
        rows = connection.execute(EVENTS_SQL, bounds).fetchall()
        fault_rows = read_faults(connection, period, margin_s)
    lines = pl.DataFrame(rows, schema=READ_COLUMNS, orient="row")
    return Read(period, lines, faults_frame(fault_rows, period.until, margin_s), campaign)


# ---------------------------------------------------------------- the export


def iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def summarize(dataset: Dataset, read: Read, source: str, margin_s: int) -> dict[str, Any]:
    windows = dataset.windows
    per_service = (
        windows.group_by("service")
        .agg(
            lines=pl.col("lines").sum(),
            windows=pl.len(),
            silent_windows=(pl.col("lines") == 0).sum(),
        )
        .sort("service")
    )

    def labelled(frame: pl.DataFrame) -> int:
        return int(frame.get_column("fault_id").is_not_null().sum())

    return {
        "source": source,
        "since": read.period.since.isoformat(),
        "until": read.period.until.isoformat(),
        "campaign": read.campaign,
        "window_s": read.period.window_s,
        "margin_s": margin_s,
        "events": dataset.events.height,
        "traces": dataset.traces.height,
        "windows": windows.height,
        "idle_windows_left_out": dataset.idle_windows,
        "keys": dataset.keys.height,
        "services": {
            row["service"]: {k: v for k, v in row.items() if k != "service"}
            for row in per_service.iter_rows(named=True)
        },
        "faults": [
            {
                **fault,
                "requested_at": iso(fault["requested_at"]),
                "ended_at": iso(fault["ended_at"]),
            }
            for fault in read.faults.select(list(FAULT_COLUMNS)).iter_rows(named=True)
        ],
        "labelled": {
            "events": labelled(dataset.events),
            "traces": labelled(dataset.traces),
            "windows": labelled(windows),
        },
    }


def export_shop(
    database_url: str,
    out_dir: Path,
    *,
    window_s: int = 60,
    margin_s: int = 120,
    since: datetime | None = None,
    until: datetime | None = None,
    campaign: int | None = None,
) -> dict[str, Any]:
    """Reads platform-db and writes the dataset's files into `out_dir`; returns the summary
    (also written as summary.json)."""
    source = where(database_url)
    log.info("reading %s", source)
    read = read_platform_db(database_url, window_s, margin_s, since, until, campaign)
    dataset = build_dataset(read.lines, read.faults, read.period)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in ("events", "traces", "windows", "keys"):
        frame: pl.DataFrame = getattr(dataset, name)
        frame.write_parquet(out_dir / f"{name}.parquet")
    summary = summarize(dataset, read, source, margin_s)
    write_json(out_dir / "summary.json", summary)
    return summary
