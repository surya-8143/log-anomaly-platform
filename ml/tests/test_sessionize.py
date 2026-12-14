"""Tests for building labelled sessions and the chronological split."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from logad.sessionize import (
    SessionError,
    SplitFractions,
    build_sessions,
    chronological_split,
    load_hdfs_labels,
    sessionize_hdfs,
)

T0 = datetime(2008, 11, 9, 20, 0, 0)


def _events(rows: list[tuple[int, int, int, list[str]]]) -> pl.DataFrame:
    """rows: (line_id, seconds after T0, template_id, block_ids)."""
    return pl.DataFrame(
        {
            "line_id": [r[0] for r in rows],
            "timestamp": [T0 + timedelta(seconds=r[1]) for r in rows],
            "template_id": [r[2] for r in rows],
            "block_ids": [r[3] for r in rows],
        },
        schema={
            "line_id": pl.UInt32,
            "timestamp": pl.Datetime("ms"),  # as events.parquet reads back (schemas.EVENTS)
            "template_id": pl.UInt32,
            "block_ids": pl.List(pl.String),
        },
    )


def _labels(**labels: bool) -> pl.DataFrame:
    return pl.DataFrame({"session_id": list(labels), "is_anomaly": list(labels.values())})


def test_sessions_keep_log_order_and_lines_can_join_several_sessions() -> None:
    events = _events(
        [
            (0, 0, 5, ["blk_a"]),
            (1, 1, 7, ["blk_b"]),
            (2, 2, 9, ["blk_a", "blk_b"]),  # e.g. a delete that names two blocks
            (3, 3, 1, []),  # mentions no block: belongs to no session
            (4, 4, 5, ["blk_a"]),
        ]
    )

    sessions = build_sessions(events.lazy(), _labels(blk_a=False, blk_b=True)).sort("session_id")

    assert sessions["session_id"].to_list() == ["blk_a", "blk_b"]
    assert sessions["template_ids"].to_list() == [[5, 9, 5], [7, 9]]
    assert sessions["length"].to_list() == [3, 2]
    assert sessions["is_anomaly"].to_list() == [False, True]
    assert sessions["start"][0] == T0
    assert sessions["end"][0] == T0 + timedelta(seconds=4)


def test_template_order_follows_line_id_not_input_order() -> None:
    events = _events([(2, 2, 3, ["blk_a"]), (0, 0, 1, ["blk_a"]), (1, 1, 2, ["blk_a"])])

    sessions = build_sessions(events.lazy(), _labels(blk_a=False))

    assert sessions["template_ids"].to_list() == [[1, 2, 3]]


def test_session_without_label_raises() -> None:
    events = _events([(0, 0, 1, ["blk_a"]), (1, 1, 1, ["blk_unlabelled"])])

    with pytest.raises(SessionError, match="no label"):
        build_sessions(events.lazy(), _labels(blk_a=False))


def test_load_hdfs_labels(tmp_path: Path) -> None:
    path = tmp_path / "anomaly_label.csv"
    path.write_text("BlockId,Label\nblk_1,Normal\nblk_-2,Anomaly\n")

    labels = load_hdfs_labels(path)

    assert labels.to_dicts() == [
        {"session_id": "blk_1", "is_anomaly": False},
        {"session_id": "blk_-2", "is_anomaly": True},
    ]


def test_unknown_label_raises(tmp_path: Path) -> None:
    path = tmp_path / "anomaly_label.csv"
    path.write_text("BlockId,Label\nblk_1,Maybe\n")

    with pytest.raises(SessionError, match="Maybe"):
        load_hdfs_labels(path)


def test_chronological_split_puts_earliest_sessions_in_train() -> None:
    # Ten sessions given out of order; session i starts at second i.
    order = [7, 2, 9, 0, 5, 3, 8, 1, 6, 4]
    sessions = pl.DataFrame(
        {
            "session_id": [f"blk_{i}" for i in order],
            "start": [T0 + timedelta(seconds=i) for i in order],
        }
    )

    split = chronological_split(sessions, SplitFractions(train=0.6, val=0.2))

    by_split = split.group_by("split").agg(pl.col("session_id")).sort("split")
    assert dict(zip(by_split["split"], by_split["session_id"].to_list(), strict=True)) == {
        "train": [f"blk_{i}" for i in range(6)],
        "val": ["blk_6", "blk_7"],
        "test": ["blk_8", "blk_9"],
    }


def test_split_ties_are_broken_by_session_id() -> None:
    sessions = pl.DataFrame({"session_id": ["blk_b", "blk_a"], "start": [T0, T0]})

    split = chronological_split(sessions, SplitFractions(train=0.5, val=0.0))

    assert split["session_id"].to_list() == ["blk_a", "blk_b"]
    assert split["split"].to_list() == ["train", "test"]


@pytest.mark.parametrize(("train", "val"), [(0.0, 0.2), (0.8, 0.2), (1.0, 0.0), (0.5, -0.1)])
def test_invalid_split_fractions(train: float, val: float) -> None:
    with pytest.raises(ValueError, match="invalid split"):
        SplitFractions(train=train, val=val)


def test_sessionize_hdfs_writes_sessions_and_stats(tmp_path: Path) -> None:
    events = _events([(i, i, i % 3, [f"blk_{i % 5}"]) for i in range(20)])
    events.write_parquet(tmp_path / "events.parquet")
    labels = tmp_path / "anomaly_label.csv"
    labels.write_text(
        "BlockId,Label\n"
        + "".join(f"blk_{i},{'Anomaly' if i == 4 else 'Normal'}\n" for i in range(5))
    )

    summary = sessionize_hdfs(
        tmp_path / "events.parquet", labels, tmp_path / "out", SplitFractions(0.6, 0.2)
    )

    sessions = pl.read_parquet(tmp_path / "out" / "sessions.parquet")
    assert sessions.height == 5
    assert {name: s["sessions"] for name, s in summary.items()} == {"train": 3, "val": 1, "test": 1}
    assert summary["test"]["anomalies"] == 1  # blk_4 starts last
    assert json.loads((tmp_path / "out" / "session_stats.json").read_text()) == summary
