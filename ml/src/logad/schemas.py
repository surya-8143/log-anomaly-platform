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


def validated(schema: pa.DataFrameSchema, frame: pl.DataFrame) -> pl.DataFrame:
    """Return ``frame`` if it meets ``schema``; otherwise raise listing every failure."""
    result: pl.DataFrame = schema.validate(frame, lazy=True)
    return result
