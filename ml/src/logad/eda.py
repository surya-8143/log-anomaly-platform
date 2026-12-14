"""The numbers behind the EDA notebook (``ml/notebooks/01-hdfs-eda.ipynb``).

They live here rather than in the notebook so they are tested, and so the
notebook stays short: it loads the data, calls these functions and draws charts.

A session's *pattern* is its exact template counts, e.g. "T1x3 T2 T3x3": two
sessions with the same pattern are identical to the count-based models.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import polars as pl

from logad.schemas import SPLITS

COUNT_COLUMN = re.compile(r"^(T\d+|OOV)$")

LABEL = pl.when(pl.col("is_anomaly")).then(pl.lit("anomalous")).otherwise(pl.lit("normal"))


def template_table(templates: pl.DataFrame, sessions: pl.DataFrame) -> pl.DataFrame:
    """Per template: lines, share of all lines, and the share of normal and of
    anomalous sessions that contain it. Most frequent first.

    ``only_in_anomalies`` marks templates that no normal session contains.
    """
    n_normal = max(sessions.filter(~pl.col("is_anomaly")).height, 1)
    n_anomalous = max(sessions.filter(pl.col("is_anomaly")).height, 1)
    per_template = (
        sessions.select("is_anomaly", pl.col("template_ids").list.unique().alias("template_id"))
        .explode("template_id")
        .group_by("template_id")
        .agg(
            normal_sessions=(~pl.col("is_anomaly")).sum(),
            anomalous_sessions=pl.col("is_anomaly").sum(),
        )
    )
    return (
        templates.join(per_template, on="template_id", how="left")
        .with_columns(pl.col("normal_sessions", "anomalous_sessions").fill_null(0))
        .with_columns(
            line_share=pl.col("occurrences") / pl.col("occurrences").sum(),
            in_normal=pl.col("normal_sessions") / n_normal,
            in_anomalous=pl.col("anomalous_sessions") / n_anomalous,
            only_in_anomalies=(pl.col("normal_sessions") == 0) & (pl.col("anomalous_sessions") > 0),
        )
        .sort("occurrences", "template_id", descending=[True, False])
    )


def share_containing_any(sessions: pl.DataFrame, template_ids: list[int]) -> pl.DataFrame:
    """Per label: the share of sessions that contain at least one of ``template_ids``."""
    ids = pl.Series(template_ids, dtype=pl.UInt32).implode()
    contains = pl.col("template_ids").list.set_intersection(ids).list.len() > 0
    return (
        sessions.group_by(LABEL.alias("label"))
        .agg(sessions=pl.len(), share=contains.mean())
        .sort("label", descending=True)
    )


def length_summary(sessions: pl.DataFrame) -> pl.DataFrame:
    """Session length (lines per block) by label: count, min, median, p90, p99, max."""
    length = pl.col("length")
    return (
        sessions.group_by(LABEL.alias("label"))
        .agg(
            sessions=pl.len(),
            min=length.min(),
            median=length.median(),
            p90=length.quantile(0.9, "nearest"),
            p99=length.quantile(0.99, "nearest"),
            max=length.max(),
        )
        .sort("label", descending=True)  # normal first
    )


def length_shares(sessions: pl.DataFrame, max_length: int = 60) -> pl.DataFrame:
    """Share of each label's sessions per length, for lengths 1 to ``max_length``.

    Longer sessions are pooled at ``max_length + 1``, so each label's shares sum to 1.
    """
    clipped = pl.min_horizontal(pl.col("length"), pl.lit(max_length + 1)).alias("length")
    lengths = pl.DataFrame({"length": range(1, max_length + 2)}, schema={"length": pl.UInt32})
    labels = sessions.select(LABEL.alias("label")).unique().sort("label", descending=True)
    counts = sessions.group_by(LABEL.alias("label"), clipped.cast(pl.UInt32)).agg(n=pl.len())
    return (
        labels.join(lengths, how="cross")
        .join(counts, on=["label", "length"], how="left")
        .with_columns(pl.col("n").fill_null(0))
        .with_columns(share=pl.col("n") / pl.col("n").sum().over("label"))
        .select("label", "length", "share")
    )


def hourly(sessions: pl.DataFrame) -> pl.DataFrame:
    """Sessions started and the anomaly ratio, per clock hour.

    Hours without sessions are kept (0 sessions, ratio null), so gaps in the log
    show as gaps instead of being skipped.
    """
    hour = pl.col("start").dt.truncate("1h")
    counts = sessions.group_by(hour.alias("hour")).agg(
        sessions=pl.len(), anomalies=pl.col("is_anomaly").sum()
    )
    first, last = sessions.select(hour.min().alias("a"), hour.max().alias("b")).row(0)
    hours = pl.DataFrame({"hour": pl.datetime_range(first, last, "1h", time_unit="ms", eager=True)})
    return (
        hours.join(counts, on="hour", how="left")
        .with_columns(pl.col("sessions", "anomalies").fill_null(0))
        .with_columns(
            ratio=pl.when(pl.col("sessions") > 0).then(pl.col("anomalies") / pl.col("sessions"))
        )
    )


def split_starts(sessions: pl.DataFrame) -> dict[str, datetime]:
    """When each split's first session starts, in split order."""
    rows = sessions.group_by("split").agg(pl.col("start").min()).sort("split").rows()
    return {str(split): start for split, start in rows}


def count_columns(features: pl.DataFrame) -> list[str]:
    return [c for c in features.columns if COUNT_COLUMN.match(c)]


def _with_pattern(features: pl.DataFrame) -> pl.DataFrame:
    counts = count_columns(features)
    return features.with_columns(
        pattern=pl.concat_str(pl.col(counts).cast(pl.String), separator=",")
    )


def describe_pattern(counts: dict[str, Any]) -> str:
    """{"T1": 3, "T2": 1, "T3": 0} -> "T1x3 T2"."""
    return " ".join(f"{name}x{n}" if n > 1 else name for name, n in counts.items() if n)


def unseen_patterns(features: pl.DataFrame) -> pl.DataFrame:
    """Per split and label: sessions, distinct patterns, and the share of sessions
    whose pattern no normal training session has."""
    keyed = _with_pattern(features)
    seen = keyed.filter((pl.col("split") == "train") & ~pl.col("is_anomaly"))["pattern"]
    return (
        keyed.group_by("split", LABEL.alias("label"))
        .agg(
            sessions=pl.len(),
            patterns=pl.col("pattern").n_unique(),
            unseen=(~pl.col("pattern").is_in(seen.unique().implode())).mean(),
        )
        .sort("split", "label", descending=[False, True])
    )


def pattern_shares(features: pl.DataFrame, top: int = 8) -> pl.DataFrame:
    """The ``top`` most common normal patterns in the test split, with each one's
    share of normal sessions in every split. Shows how the normal mix drifts."""
    keyed = _with_pattern(features.filter(~pl.col("is_anomaly")))
    shares = (
        keyed.group_by("split", "pattern")
        .agg(n=pl.len())
        .with_columns(share=pl.col("n") / pl.col("n").sum().over("split"))
    )
    splits = list(SPLITS.categories)
    wide = shares.with_columns(pl.col("split").cast(pl.String)).pivot(
        on="split", index="pattern", values="share"
    )
    wide = wide.with_columns(
        [pl.lit(0.0).alias(s) for s in splits if s not in wide.columns]
    ).fill_null(0.0)
    best = wide.sort("test", "train", "pattern", descending=[True, True, False]).head(top)
    counts = count_columns(features)
    examples = keyed.unique("pattern").select("pattern", *counts)
    described = {
        row.pop("pattern"): describe_pattern(row)
        for row in examples.filter(pl.col("pattern").is_in(best["pattern"].implode())).to_dicts()
    }
    return best.select(pl.col("pattern").replace_strict(described).alias("pattern"), *splits)


def false_alarm_patterns(
    features: pl.DataFrame,
    scores: pl.DataFrame,
    model: str,
    threshold: float,
    split: str = "test",
    top: int = 5,
) -> pl.DataFrame:
    """The patterns behind a model's false alarms (normal sessions it flags) in ``split``."""
    flagged = scores.filter(
        (pl.col("split") == split) & ~pl.col("is_anomaly") & (pl.col(f"score_{model}") >= threshold)
    )
    counts = count_columns(features)
    alarms = flagged.join(features.select("session_id", *counts), on="session_id")
    grouped = (
        alarms.group_by(counts)
        .agg(false_alarms=pl.len())
        .sort("false_alarms", descending=True)
        .head(top)
    )
    return pl.DataFrame(
        {
            "pattern": [describe_pattern(r) for r in grouped.select(counts).to_dicts()],
            "false_alarms": grouped["false_alarms"],
            "share": grouped["false_alarms"] / max(alarms.height, 1),
        }
    )
