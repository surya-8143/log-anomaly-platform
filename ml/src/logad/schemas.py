"""Data contracts for the pipeline's Parquet files (pandera).

Each stage checks the table it is about to write. A bug that changes a column's
type or breaks a rule (a session whose length does not match its template list,
a validation session older than a training one, a NaN score) then stops the
stage that caused it, instead of quietly reaching a model three stages later.

The schemas describe each table as Polars reads it back from Parquet: for
example, timestamps are in milliseconds, because Polars has no seconds unit.
"""

from __future__ import annotations

import pandera.polars as pa
import polars as pl
from pandera.api.polars.types import PolarsData

#: The chronological splits, in time order (ADR 0003).
SPLITS = pl.Enum(["train", "val", "test"])

BLOCK_ID = r"^blk_-?\d+$"


def _block_ids_look_right(data: PolarsData) -> pl.LazyFrame:
    return data.lazyframe.select(
        pl.col(data.key).list.eval(pl.element().str.contains(BLOCK_ID)).list.all()
    )


def _start_not_after_end(data: PolarsData) -> pl.LazyFrame:
    return data.lazyframe.select(pl.col("start") <= pl.col("end"))


def _length_matches_template_ids(data: PolarsData) -> pl.LazyFrame:
    return data.lazyframe.select(pl.col("length") == pl.col("template_ids").list.len())


def _splits_in_time_order(data: PolarsData) -> pl.LazyFrame:
    # Sorting an Enum follows its category order: train, val, test. Each split's
    # first session may share a start time with the previous split's last one.
    by_split = (
        data.lazyframe.group_by("split")
        .agg(first=pl.col("start").min(), last=pl.col("start").max())
        .sort("split")
    )
    return by_split.select((pl.col("first") >= pl.col("last").shift(1)).fill_null(True))


def _finite(data: PolarsData) -> pl.LazyFrame:
    return data.lazyframe.select(pl.col(data.key).is_finite())


#: events.parquet (parse): one row per parsed log line.
EVENTS = pa.DataFrameSchema(
    {
        "line_id": pa.Column(pl.UInt32, unique=True),
        "timestamp": pa.Column(pl.Datetime("ms")),
        "pid": pa.Column(pl.UInt32),
        "level": pa.Column(pl.String, pa.Check.str_matches(r"^[A-Z]+$")),
        "component": pa.Column(pl.String, pa.Check.str_length(min_value=1)),
        "template_id": pa.Column(pl.UInt32, pa.Check.ge(1)),
        "block_ids": pa.Column(
            pl.List(pl.String), pa.Check(_block_ids_look_right, error="block IDs are blk_<n>")
        ),
    },
    strict=True,
    name="events",
)

#: templates.parquet (parse): one row per template Drain learnt.
TEMPLATES = pa.DataFrameSchema(
    {
        "template_id": pa.Column(pl.UInt32, pa.Check.ge(1), unique=True),
        "template": pa.Column(pl.String, pa.Check.str_length(min_value=1)),
        "occurrences": pa.Column(pl.UInt64, pa.Check.ge(1)),
    },
    strict=True,
    name="templates",
)

#: sessions.parquet (sessionize): one row per HDFS block, labelled and split.
SESSIONS = pa.DataFrameSchema(
    {
        "session_id": pa.Column(pl.String, pa.Check.str_matches(BLOCK_ID), unique=True),
        "start": pa.Column(pl.Datetime("ms")),
        "end": pa.Column(pl.Datetime("ms")),
        "template_ids": pa.Column(pl.List(pl.UInt32)),
        "length": pa.Column(pl.UInt32, pa.Check.ge(1)),
        "is_anomaly": pa.Column(pl.Boolean),
        "split": pa.Column(SPLITS),
    },
    checks=[
        pa.Check(_start_not_after_end, error="start <= end"),
        pa.Check(_length_matches_template_ids, error="length == number of template IDs"),
        pa.Check(_splits_in_time_order, error="train, then val, then test in time"),
    ],
    strict=True,
    name="sessions",
)

#: features.parquet (featurize): one count column per template (T1, T2, ...) plus OOV.
FEATURES = pa.DataFrameSchema(
    {
        "session_id": pa.Column(pl.String, unique=True),
        "split": pa.Column(SPLITS),
        "is_anomaly": pa.Column(pl.Boolean),
        r"^(T\d+|OOV)$": pa.Column(pl.UInt32, regex=True),
    },
    strict=True,
    name="features",
)

#: scores.parquet (train): one anomaly-score column per model, for val and test sessions.
SCORES = pa.DataFrameSchema(
    {
        "session_id": pa.Column(pl.String, unique=True),
        "split": pa.Column(SPLITS, pa.Check.isin(["val", "test"])),
        "is_anomaly": pa.Column(pl.Boolean),
        r"^score_\w+$": pa.Column(pl.Float64, pa.Check(_finite, error="finite"), regex=True),
    },
    strict=True,
    name="scores",
)


# ---------------------------------------------------------------- the shop (logad.shop)

#: Times from platform-db: UTC, to the microsecond (Postgres keeps no more).
SHOP_TIME = pl.Datetime("us", "UTC")
SEVERITIES = ["debug", "info", "warn", "error", "fatal"]


def _length_matches_keys(data: PolarsData) -> pl.LazyFrame:
    return data.lazyframe.select(pl.col("length") == pl.col("keys").list.len())


def _window_counts_add_up(data: PolarsData) -> pl.LazyFrame:
    return data.lazyframe.select(
        (pl.col("lines") == pl.col("keys").list.len())
        & (pl.col("requests") <= pl.col("lines"))
        & (pl.col("server_errors") <= pl.col("requests"))
    )


def _one_window_per_service_and_start(data: PolarsData) -> pl.LazyFrame:
    return data.lazyframe.select(pl.struct("service", "start").is_unique())


#: events.parquet (export): one row per log line the shop wrote, with its key and label.
SHOP_EVENTS = pa.DataFrameSchema(
    {
        "time": pa.Column(SHOP_TIME),
        "event_id": pa.Column(pl.String, pa.Check.str_matches(r"^[0-9a-f]{32}$"), unique=True),
        "service": pa.Column(pl.String, pa.Check.str_length(min_value=1)),
        "severity": pa.Column(pl.String, pa.Check.isin(SEVERITIES), nullable=True),
        "template_id": pa.Column(pl.UInt32, pa.Check.ge(1)),
        "template": pa.Column(pl.String),
        "method": pa.Column(pl.String, nullable=True),
        "route": pa.Column(pl.String, nullable=True),
        "status_code": pa.Column(pl.Int32, pa.Check.in_range(100, 599), nullable=True),
        "duration_ms": pa.Column(pl.Float64, pa.Check.ge(0), nullable=True),
        "trace_id": pa.Column(pl.String, nullable=True),
        "key": pa.Column(pl.String, pa.Check.str_length(min_value=1)),
        "fault_id": pa.Column(pl.Int64, nullable=True),
    },
    strict=True,
    name="shop events",
)

#: traces.parquet (export): one row per trace, its keys in time order.
SHOP_TRACES = pa.DataFrameSchema(
    {
        "trace_id": pa.Column(pl.String, pa.Check.str_matches(r"^[0-9a-f]{32}$"), unique=True),
        "start": pa.Column(SHOP_TIME),
        "end": pa.Column(SHOP_TIME),
        "services": pa.Column(pl.List(pl.String)),
        "keys": pa.Column(pl.List(pl.String)),
        "length": pa.Column(pl.UInt32, pa.Check.ge(1)),
        "errors": pa.Column(pl.UInt32),
        "fault_id": pa.Column(pl.Int64, nullable=True),
    },
    checks=[
        pa.Check(_start_not_after_end, error="start <= end"),
        pa.Check(_length_matches_keys, error="length == number of keys"),
    ],
    strict=True,
    name="shop traces",
)

#: windows.parquet (export): one row per service and window; an empty one is a silence.
SHOP_WINDOWS = pa.DataFrameSchema(
    {
        "service": pa.Column(pl.String, pa.Check.str_length(min_value=1)),
        "start": pa.Column(SHOP_TIME),
        "end": pa.Column(SHOP_TIME),
        "keys": pa.Column(pl.List(pl.String)),
        "lines": pa.Column(pl.UInt32),
        "errors": pa.Column(pl.UInt32),
        "warnings": pa.Column(pl.UInt32),
        "requests": pa.Column(pl.UInt32),
        "server_errors": pa.Column(pl.UInt32),
        r"^duration_(p50|p95|max)_ms$": pa.Column(
            pl.Float64, pa.Check.ge(0), nullable=True, regex=True
        ),
        "fault_id": pa.Column(pl.Int64, nullable=True),
    },
    checks=[
        pa.Check(_start_not_after_end, error="start <= end"),
        pa.Check(_window_counts_add_up, error="lines == keys; server errors <= requests <= lines"),
        pa.Check(_one_window_per_service_and_start, error="one window per service and start"),
    ],
    strict=True,
    name="shop windows",
)

#: keys.parquet (export): the vocabulary, most frequent first.
SHOP_KEYS = pa.DataFrameSchema(
    {
        "key": pa.Column(pl.String, unique=True),
        "service": pa.Column(pl.String),
        "severity": pa.Column(pl.String, nullable=True),
        "template": pa.Column(pl.String),
        "method": pa.Column(pl.String, nullable=True),
        "route": pa.Column(pl.String, nullable=True),
        "status_code": pa.Column(pl.Int32, nullable=True),
        "lines": pa.Column(pl.UInt32, pa.Check.ge(1)),
    },
    strict=True,
    name="shop keys",
)


def validated(schema: pa.DataFrameSchema, frame: pl.DataFrame) -> pl.DataFrame:
    """Return ``frame`` if it meets ``schema``; otherwise raise listing every failure."""
    result: pl.DataFrame = schema.validate(frame, lazy=True)
    return result
