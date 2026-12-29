"""The tables of ``logad training-data`` (ADR 0104, logad.training_data), as logad.schemas
has the others'. They are in a file of their own because DVC trains the HDFS models again
whenever ``schemas.py`` changes, and these have nothing to do with them."""

from __future__ import annotations

import pandera.polars as pa
import polars as pl
from pandera.polars import PolarsData

from logad.schemas import (
    SHOP_TIME,
    SHOP_WINDOWS,
    _length_matches_keys,
    _one_window_per_service_and_start,
    _start_not_after_end,
)


def _key_lines_add_up(data: PolarsData) -> pl.LazyFrame:
    keys = pl.col("keys").list
    return data.lazyframe.select(
        (keys.len() == pl.col("key_lines").list.len())
        & (keys.n_unique() == keys.len())
        & (pl.col("key_lines").list.sum() == pl.col("lines"))
        & (pl.col("requests") <= pl.col("lines"))
        & (pl.col("server_errors") <= pl.col("requests"))
    )


def _normal_means_no_fault(data: PolarsData) -> pl.LazyFrame:
    return data.lazyframe.select(~pl.col("normal") | pl.col("fault_id").is_null())


#: What `logad training-data` says of each row's minute (ADR 0104).
_MINUTE_LABELS = {
    "fault_id": pa.Column(pl.Int64, nullable=True),
    "incident_id": pa.Column(pl.String, nullable=True),
    "normal": pa.Column(pl.Boolean),
}

#: windows.parquet (training-data): as SHOP_WINDOWS, with each key once in `keys` and how
#: many lines it had in `key_lines`.
TRAINING_WINDOWS = pa.DataFrameSchema(
    {
        **{name: column for name, column in SHOP_WINDOWS.columns.items() if name != "fault_id"},
        "key_lines": pa.Column(pl.List(pl.UInt32)),
        **_MINUTE_LABELS,
    },
    checks=[
        pa.Check(_start_not_after_end, error="start <= end"),
        pa.Check(_key_lines_add_up, error="each key once, with its lines; they add up"),
        pa.Check(_one_window_per_service_and_start, error="one window per service and start"),
        pa.Check(_normal_means_no_fault, error="a minute with a fault is not normal"),
    ],
    strict=True,
    name="training windows",
)

#: traces.parquet (training-data): one row per minute and pattern (a trace's keys, sorted),
#: with how many traces had it.
TRAINING_TRACES = pa.DataFrameSchema(
    {
        "start": pa.Column(SHOP_TIME),
        "end": pa.Column(SHOP_TIME),
        "keys": pa.Column(pl.List(pl.String)),
        "length": pa.Column(pl.UInt32, pa.Check.ge(1)),
        "errors": pa.Column(pl.UInt32),
        "traces": pa.Column(pl.UInt32, pa.Check.ge(1)),
        **_MINUTE_LABELS,
    },
    checks=[
        pa.Check(_start_not_after_end, error="start <= end"),
        pa.Check(_length_matches_keys, error="length == number of keys"),
        pa.Check(_normal_means_no_fault, error="a minute with a fault is not normal"),
    ],
    strict=True,
    name="training traces",
)
