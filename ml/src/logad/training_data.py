"""What the live models can learn from again: the minutes the detector kept (ADR 0104).

Log lines are deleted after a week, so ``logad export`` (ADR 0032) cannot give a retraining
its data. The detector keeps every minute it judged, counted (``detector.training_windows``
and ``detector.training_traces``), and :func:`export_training` reads them:

================  ===========================  ==========================================
File              One row per                  For
================  ===========================  ==========================================
windows.parquet   service and minute           the window model: each key once, in `keys`,
                                               with how many lines it had in `key_lines`
traces.parquet    pattern and minute           the trace model: a pattern's keys, and how
                                               many of the minute's traces had it
summary.json      export                       what was read, and how much of it is normal
================  ===========================  ==========================================

**Which minutes are normal** is decided here, not when they are stored, as a fault or an
incident may be known only later. A minute is `normal` unless it meets

- **a fault of chaos** (`fault_id`), from the request until ``margin_s`` after its end, as
  ``logad export`` labels it; or
- **a serious incident** (`incident_id`), from its first anomaly to the end of its last one:
  one with error lines or a silent service (severity major or critical, ADR 0041). An open
  incident is not over: every minute since its start counts.

**The minutes of a minor incident stay normal** (ADR 0105), though they are named too. Most
are false alarms of the model that runs. A new model that never saw them would repeat every
one. What it learns from them, it must still prove (``logad.gate``).

**When the shop itself was changed** so that it writes more errors, no model could learn it
by that rule. Then ``incidents_are_normal`` says that the incidents since are the change:
only faults count.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, LiteralString, cast

import polars as pl

from logad.files import write_json
from logad.schemas import SHOP_TIME, validated
from logad.shop import (
    COUNTS,
    ExportError,
    Period,
    connect,
    faults_frame,
    has_table,
    read_faults,
    where,
)
from logad.training_schemas import TRAINING_TRACES, TRAINING_WINDOWS

if TYPE_CHECKING:
    import psycopg

log = logging.getLogger(__name__)

ROWS = 10_000  # read at a time
MINOR = "minor"  # an incident without error lines or a silent service (ADR 0041)
MICROSECOND = timedelta(microseconds=1)

PERIOD_SQL = """
SELECT min(start_at), max(end_at), count(DISTINCT end_at - start_at),
       extract(epoch FROM min(end_at - start_at))::int
FROM detector.training_windows
WHERE start_at >= coalesce(%(since)s, '-infinity'::timestamptz)
  AND start_at < coalesce(%(until)s, 'infinity'::timestamptz)
"""

WINDOWS_SQL = """
SELECT service, start_at, end_at, k.keys, k.key_lines, lines, errors, warnings, requests,
       server_errors, duration_p50_ms, duration_p95_ms, duration_max_ms
FROM detector.training_windows w,
     LATERAL (SELECT coalesce(array_agg(key ORDER BY key COLLATE "C"), '{}') AS keys,
                     coalesce(array_agg(value::int ORDER BY key COLLATE "C"), '{}') AS key_lines
              FROM jsonb_each_text(w.keys)) k
WHERE start_at >= %(since)s AND start_at < %(until)s
ORDER BY start_at, service
"""

TRACES_SQL = """
SELECT start_at, ARRAY(SELECT jsonb_array_elements_text(t.keys)), traces, errors
FROM detector.training_traces t
WHERE start_at >= %(since)s AND start_at < %(until)s
ORDER BY start_at, traces DESC, pattern_id
"""

INCIDENTS_SQL = """
SELECT incident_id, started_at,
       CASE WHEN status = 'open' THEN %(until)s::timestamptz ELSE last_end_at END, severity
FROM incidents.incidents
WHERE started_at < %(until)s AND (status = 'open' OR last_end_at > %(since)s)
ORDER BY started_at, incident_id
"""

WINDOW_COLUMNS: dict[str, pl.DataType] = {
    "service": pl.String(),
    "start": SHOP_TIME,
    "end": SHOP_TIME,
    "keys": pl.List(pl.String()),
    "key_lines": pl.List(pl.UInt32()),
    **dict.fromkeys(COUNTS, pl.UInt32()),
    **dict.fromkeys(("duration_p50_ms", "duration_p95_ms", "duration_max_ms"), pl.Float64()),
}
TRACE_COLUMNS: dict[str, pl.DataType] = {
    "start": SHOP_TIME,
    "keys": pl.List(pl.String()),
    "traces": pl.UInt32(),
    "errors": pl.UInt32(),
}
INCIDENT_COLUMNS: dict[str, pl.DataType] = {
    "id": pl.String(),
    "start": SHOP_TIME,
    "end": SHOP_TIME,
    "severity": pl.String(),
}


class NotEnoughDataError(ValueError):
    """Too few minutes or faults to train on, or to tell which model is better. An answer, not
    a failure."""


class NothingKeptError(NotEnoughDataError, ExportError):
    """The detector has kept no minute of the time asked for. It may have just started."""


@dataclass(frozen=True)
class Kept:
    """What platform-db has of the period: the tables as read, without labels."""

    period: Period
    windows: pl.DataFrame  # WINDOW_COLUMNS
    traces: pl.DataFrame  # TRACE_COLUMNS
    faults: pl.DataFrame  # as logad.shop.faults_frame gives them
    incidents: pl.DataFrame  # INCIDENT_COLUMNS


@dataclass(frozen=True)
class TrainingSet:
    windows: pl.DataFrame  # TRAINING_WINDOWS
    traces: pl.DataFrame  # TRAINING_TRACES
    minutes: pl.DataFrame  # start, fault_id, incident_id, normal


# ---------------------------------------------------------------- which minutes are normal


def labels(starts: pl.Series, length: timedelta, spans: pl.DataFrame, *, end: bool) -> pl.Series:
    """For each minute (`starts`, sorted), the ID of the latest span (id, start, end) that it
    meets, or null. `end` says whether a span's end is part of it. The same rule as
    ``logad.shop.with_fault_ids``, for the many spans that weeks of incidents are."""
    at = starts.dt.epoch("us")
    found: list[Any] = [None] * at.len()
    for span in spans.sort("start", "id").iter_rows(named=True):
        begins, ends = (
            pl.Series([span[name]], dtype=SHOP_TIME).dt.epoch("us").item()
            for name in ("start", "end")
        )
        # The first minute that ends after the span begins, and the first that begins after it.
        first = at.search_sorted(begins - length // MICROSECOND, side="right")
        after = at.search_sorted(ends, side="right" if end else "left")
        found[first:after] = [span["id"]] * (after - first)
    return pl.Series(found, dtype=spans.schema["id"])


def label_minutes(kept: Kept, *, incidents_are_normal: bool = False) -> pl.DataFrame:
    """Every minute kept, with the fault and the incident it meets, and whether it is normal."""
    starts = kept.windows.get_column("start").unique().sort()
    length = timedelta(seconds=kept.period.window_s)
    faults = labels(starts, length, kept.faults, end=True)
    serious = kept.incidents.filter(pl.col("severity") != MINOR)
    if incidents_are_normal:
        serious = serious.clear()
    return pl.DataFrame(
        {
            "start": starts,
            "fault_id": faults,
            "incident_id": labels(starts, length, kept.incidents, end=False),
            "normal": faults.is_null() & labels(starts, length, serious, end=False).is_null(),
        }
    )


# ---------------------------------------------------------------- the tables


def with_silence(windows: pl.DataFrame, minutes: pl.DataFrame) -> pl.DataFrame:
    """One row per minute for every service since its first one. The detector has a row for a
    silent minute only of the services its model knows, so a new one's are added here."""
    first = windows.group_by("service").agg(first=pl.col("start").min())
    grid = minutes.join(first, how="cross").filter(pl.col("start") >= pl.col("first"))
    length = windows.get_column("end")[0] - windows.get_column("start")[0]
    return (
        grid.drop("first")
        .join(windows, on=["start", "service"], how="left")
        .with_columns(
            pl.col("start").add(length).cast(SHOP_TIME).alias("end"),
            pl.col("keys", "key_lines").fill_null([]),
            pl.col(*COUNTS).fill_null(0),
        )
        .select(*WINDOW_COLUMNS, "fault_id", "incident_id", "normal")
        .sort("start", "service")
    )


def build_training(kept: Kept, *, incidents_are_normal: bool = False) -> TrainingSet:
    """The tables, with every row labelled as its minute is."""
    minutes = label_minutes(kept, incidents_are_normal=incidents_are_normal)
    length = timedelta(seconds=kept.period.window_s)
    traces = (
        kept.traces.with_columns(
            # A trace's end is its last line's time: the minute's last microsecond at most.
            end=pl.col("start") + (length - MICROSECOND),
            length=pl.col("keys").list.len().cast(pl.UInt32),
        )
        .join(minutes, on="start", how="inner", maintain_order="left")
        .select(*TRAINING_TRACES.columns)
    )
    return TrainingSet(
        windows=validated(TRAINING_WINDOWS, with_silence(kept.windows, minutes)),
        traces=validated(TRAINING_TRACES, traces),
        minutes=minutes,
    )


# ---------------------------------------------------------------- platform-db


def _read(
    connection: psycopg.Connection[Any],
    sql: LiteralString,
    bounds: Mapping[str, Any],
    columns: Mapping[str, pl.DataType],
) -> pl.DataFrame:
    """The rows as a table, `ROWS` at a time: as Python objects, weeks of them take far more
    memory than as a table."""
    parts = [pl.DataFrame(schema=columns)]
    with connection.cursor(name="training_data") as cursor:
        cursor.execute(sql, bounds)
        while rows := cursor.fetchmany(ROWS):
            parts.append(pl.DataFrame(rows, schema=columns, orient="row"))
    return pl.concat(parts)


def read_training(
    database_url: str, margin_s: int, since: datetime | None = None, until: datetime | None = None
) -> Kept:
    """The minutes kept in [since, until), by default all of them, with the faults and
    incidents that meet them. Needs the `platform` extra (psycopg)."""
    with connect(database_url) as connection:
        if not has_table(connection, "detector.training_windows"):
            raise ExportError(
                "platform-db has no detector.training_windows: start the detector"
                " (`task up PROFILES=pipeline,ml,detector`), which makes it"
            )
        found = connection.execute(PERIOD_SQL, {"since": since, "until": until}).fetchone()
        if found is None or found[0] is None:
            raise NothingKeptError("the detector has kept no minutes of that time")
        first, last, lengths, window_s = found
        if lengths > 1:
            raise ExportError(
                f"the minutes kept have {lengths} different lengths: give --since the time the"
                " window model's last changed"
            )
        period = Period(first, last, window_s)
        bounds = {"since": first, "until": last}
        windows = _read(connection, WINDOWS_SQL, bounds, WINDOW_COLUMNS)
        traces = _read(connection, TRACES_SQL, bounds, TRACE_COLUMNS)
        faults = read_faults(connection, period, margin_s)
        incidents = (
            _read(connection, INCIDENTS_SQL, bounds, INCIDENT_COLUMNS)
            if has_table(connection, "incidents.incidents")
            else pl.DataFrame(schema=INCIDENT_COLUMNS)
        )
    return Kept(period, windows, traces, faults_frame(faults, period.until, margin_s), incidents)


# ---------------------------------------------------------------- the export


def summarize(
    training: TrainingSet, kept: Kept, source: str, margin_s: int, *, incidents_are_normal: bool
) -> dict[str, Any]:
    minutes, windows, traces = training.minutes, training.windows, training.traces
    faulty = pl.col("fault_id").is_not_null()
    services = (
        windows.group_by("service")
        .agg(
            minutes=pl.len(),
            silent=(pl.col("lines") == 0).sum(),
            lines=pl.col("lines").cast(pl.Int64).sum(),
        )
        .sort("service")
    )
    return {
        "source": source,
        "since": kept.period.since.isoformat(),
        "until": kept.period.until.isoformat(),
        "window_s": kept.period.window_s,
        "margin_s": margin_s,
        "incidents_are_normal": incidents_are_normal,
        "minutes": minutes.height,
        "normal": minutes.filter("normal").height,
        "in_faults": minutes.filter(faulty).height,
        "in_incidents_only": minutes.filter(~faulty & ~pl.col("normal")).height,  # serious ones
        "traces": int(cast(int, traces.get_column("traces").cast(pl.Int64).sum())),
        "patterns": traces.get_column("keys").n_unique(),
        "patterns_normal": traces.filter("normal").get_column("keys").n_unique(),
        "services": {row.pop("service"): row for row in services.to_dicts()},
    }


def export_training(
    database_url: str,
    out_dir: Path,
    *,
    margin_s: int = 120,
    since: datetime | None = None,
    until: datetime | None = None,
    incidents_are_normal: bool = False,
) -> dict[str, Any]:
    """Writes the files to `out_dir` (see the module's docstring); returns the summary."""
    kept = read_training(database_url, margin_s, since, until)
    training = build_training(kept, incidents_are_normal=incidents_are_normal)
    summary = summarize(
        training, kept, where(database_url), margin_s, incidents_are_normal=incidents_are_normal
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    training.windows.write_parquet(out_dir / "windows.parquet")
    training.traces.write_parquet(out_dir / "traces.parquet")
    write_json(out_dir / "summary.json", summary)
    log.info("wrote %s: %d minutes, %d normal", out_dir, summary["minutes"], summary["normal"])
    return summary
