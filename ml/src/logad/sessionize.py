"""Group parsed log lines into labelled sessions and split them by time.

For HDFS a session is one block (``blk_...``): the ordered template IDs of every
line that mentions it. Labels are per block, from Loghub's ``anomaly_label.csv``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import polars as pl

from logad.files import write_json
from logad.schemas import SESSIONS, SPLITS, validated


class SessionError(ValueError):
    """The events and labels do not fit together."""


@dataclass(frozen=True)
class SplitFractions:
    """Fractions of sessions, in time order. Test gets the rest."""

    train: float = 0.6
    val: float = 0.2

    def __post_init__(self) -> None:
        if not (0 < self.train < 1 and 0 <= self.val < 1 and self.train + self.val < 1):
            raise ValueError(f"invalid split fractions: train={self.train}, val={self.val}")


def load_hdfs_labels(path: Path) -> pl.DataFrame:
    """Read ``anomaly_label.csv`` (BlockId,Label) into (session_id, is_anomaly)."""
    labels = pl.read_csv(path, schema={"BlockId": pl.String, "Label": pl.String})
    unknown = set(labels["Label"].unique().to_list()) - {"Normal", "Anomaly"}
    if unknown:
        raise SessionError(f"unknown labels in {path.name}: {sorted(unknown)}")
    return labels.select(
        pl.col("BlockId").alias("session_id"),
        (pl.col("Label") == "Anomaly").alias("is_anomaly"),
    )


def build_sessions(events: pl.LazyFrame, labels: pl.DataFrame) -> pl.DataFrame:
    """One row per block: start, end, length, ordered template IDs and label."""
    sessions = (
        events.select("line_id", "timestamp", "template_id", "block_ids")
        .explode("block_ids")  # a line that mentions 3 blocks joins 3 sessions
        .drop_nulls("block_ids")  # lines that mention no block
        .rename({"block_ids": "session_id"})
        .sort("line_id")
        # Polars keeps row order inside each group, so template_ids stay in log order.
        .group_by("session_id")
        .agg(
            start=pl.col("timestamp").min(),
            end=pl.col("timestamp").max(),
            template_ids=pl.col("template_id"),
        )
        .with_columns(length=pl.col("template_ids").list.len().cast(pl.UInt32))
        .collect()
    )
    labelled = sessions.join(labels, on="session_id", how="left", validate="1:1")
    unlabelled = labelled["is_anomaly"].null_count()
    if unlabelled:
        raise SessionError(f"{unlabelled:,} sessions have no label")
    return labelled


def chronological_split(sessions: pl.DataFrame, fractions: SplitFractions) -> pl.DataFrame:
    """Add a ``split`` column: the earliest sessions are train, then val, then test.

    Sorting by start time (block ID breaks ties) means the model learns from the
    past and is judged on the future, as it would be in production.
    """
    n_train = round(sessions.height * fractions.train)
    n_val = round(sessions.height * fractions.val)
    position = pl.int_range(pl.len())
    return sessions.sort("start", "session_id").with_columns(
        split=pl.when(position < n_train)
        .then(pl.lit("train"))
        .when(position < n_train + n_val)
        .then(pl.lit("val"))
        .otherwise(pl.lit("test"))
        .cast(SPLITS)
    )


def split_summary(sessions: pl.DataFrame) -> dict[str, dict[str, float | int | str]]:
    """Per split: session count, anomalies, anomaly ratio, mean length and time range."""
    summary = (
        sessions.group_by("split")
        .agg(
            sessions=pl.len(),
            anomalies=pl.col("is_anomaly").sum(),
            mean_length=pl.col("length").mean().round(2),
            first_start=pl.col("start").min().dt.to_string("%Y-%m-%d %H:%M:%S"),
            last_start=pl.col("start").max().dt.to_string("%Y-%m-%d %H:%M:%S"),
        )
        .with_columns(anomaly_ratio=(pl.col("anomalies") / pl.col("sessions")).round(4))
        .sort("split")
    )
    return {row.pop("split"): row for row in summary.to_dicts()}


def sessionize_hdfs(
    events_path: Path, labels_path: Path, out_dir: Path, fractions: SplitFractions
) -> dict[str, dict[str, float | int | str]]:
    """events.parquet + anomaly_label.csv -> sessions.parquet and session_stats.json."""
    sessions = chronological_split(
        build_sessions(pl.scan_parquet(events_path), load_hdfs_labels(labels_path)), fractions
    )
    validated(SESSIONS, sessions)
    out_dir.mkdir(parents=True, exist_ok=True)
    sessions.write_parquet(out_dir / "sessions.parquet", compression="zstd")
    summary = split_summary(sessions)
    write_json(out_dir / "session_stats.json", summary)
    return summary
