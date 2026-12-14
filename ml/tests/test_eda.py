"""Tests for the EDA numbers (logad.eda), on small hand-made tables."""

from __future__ import annotations

from datetime import datetime, timedelta

import polars as pl
import pytest

from logad import eda
from logad.schemas import SPLITS

T0 = datetime(2008, 11, 9, 20, 0, 0)


def _sessions(rows: list[tuple[str, int, list[int], bool, str]]) -> pl.DataFrame:
    """rows: (session_id, minutes after T0, template_ids, is_anomaly, split)."""
    return pl.DataFrame(
        {
            "session_id": [r[0] for r in rows],
            "start": [T0 + timedelta(minutes=r[1]) for r in rows],
            "template_ids": [r[2] for r in rows],
            "length": [len(r[2]) for r in rows],
            "is_anomaly": [r[3] for r in rows],
            "split": [r[4] for r in rows],
        },
        schema={
            "session_id": pl.String,
            "start": pl.Datetime("ms"),
            "template_ids": pl.List(pl.UInt32),
            "length": pl.UInt32,
            "is_anomaly": pl.Boolean,
            "split": SPLITS,
        },
    )


def _features(rows: list[tuple[str, str, bool, int, int]]) -> pl.DataFrame:
    """rows: (session_id, split, is_anomaly, T1 count, T2 count)."""
    return pl.DataFrame(
        rows,
        schema={
            "session_id": pl.String,
            "split": SPLITS,
            "is_anomaly": pl.Boolean,
            "T1": pl.UInt32,
            "T2": pl.UInt32,
        },
        orient="row",
    )


SESSIONS = _sessions(
    [
        ("blk_1", 0, [1, 1, 2], False, "train"),
        ("blk_2", 10, [1, 2], False, "train"),
        ("blk_3", 20, [1, 3], True, "train"),  # template 3 only in an anomaly
        ("blk_4", 130, [1, 2], False, "val"),  # 2 hours later: 21:00 has no sessions
        ("blk_5", 140, [1] * 70, True, "test"),  # longer than max_length
    ]
)
TEMPLATES = pl.DataFrame(
    {
        "template_id": [1, 2, 3, 4],
        "template": ["a <*>", "b", "c failed", "never in a session"],
        "occurrences": [75, 3, 1, 1],
    },
    schema={"template_id": pl.UInt32, "template": pl.String, "occurrences": pl.UInt64},
)


def test_template_table() -> None:
    table = eda.template_table(TEMPLATES, SESSIONS)

    assert table["template_id"].to_list() == [1, 2, 3, 4]  # most lines first
    row = {r["template_id"]: r for r in table.to_dicts()}
    assert row[1]["line_share"] == pytest.approx(75 / 80)
    assert row[2]["in_normal"] == 1.0  # every normal session has template 2
    assert row[2]["in_anomalous"] == 0.0
    assert row[3]["only_in_anomalies"] is True
    assert row[3]["in_anomalous"] == 0.5
    assert row[4]["only_in_anomalies"] is False  # in no session at all
    assert row[4]["normal_sessions"] == row[4]["anomalous_sessions"] == 0


def test_share_containing_any() -> None:
    table = eda.share_containing_any(SESSIONS, [3, 4])

    assert table.rows() == [("normal", 3, 0.0), ("anomalous", 2, 0.5)]


def test_length_summary_puts_normal_first() -> None:
    summary = eda.length_summary(SESSIONS)

    assert summary["label"].to_list() == ["normal", "anomalous"]
    normal = summary.row(0, named=True)
    assert (normal["sessions"], normal["min"], normal["max"]) == (3, 2, 3)
    assert summary.row(1, named=True)["max"] == 70


def test_length_shares_pool_long_sessions_and_sum_to_one() -> None:
    shares = eda.length_shares(SESSIONS, max_length=60)

    assert shares.group_by("label").agg(pl.col("share").sum())["share"].to_list() == [
        pytest.approx(1.0),
        pytest.approx(1.0),
    ]
    anomalous = shares.filter(pl.col("label") == "anomalous")
    assert anomalous["length"].max() == 61  # the pool for lengths above 60
    assert anomalous.filter(pl.col("length") == 61)["share"].item() == 0.5
    assert shares.filter(pl.col("label") == "normal").height == 61  # zeros kept


def test_hourly_keeps_empty_hours() -> None:
    hours = eda.hourly(SESSIONS)

    assert hours["hour"].to_list() == [T0, T0 + timedelta(hours=1), T0 + timedelta(hours=2)]
    assert hours["sessions"].to_list() == [3, 0, 2]
    assert hours["ratio"].to_list() == [pytest.approx(1 / 3), None, 0.5]


def test_split_starts_in_split_order() -> None:
    assert eda.split_starts(SESSIONS) == {
        "train": T0,
        "val": T0 + timedelta(minutes=130),
        "test": T0 + timedelta(minutes=140),
    }


def test_describe_pattern() -> None:
    assert eda.describe_pattern({"T1": 3, "T2": 1, "T3": 0, "OOV": 2}) == "T1x3 T2 OOVx2"


FEATURES = _features(
    [
        ("blk_1", "train", False, 3, 1),
        ("blk_2", "train", False, 3, 1),
        ("blk_3", "train", False, 3, 0),
        ("blk_4", "val", False, 3, 1),
        ("blk_5", "test", False, 3, 0),
        ("blk_6", "test", False, 2, 0),  # a normal pattern training never saw
        ("blk_7", "test", True, 3, 1),  # an anomaly that looks like training normals
    ]
)


def test_unseen_patterns() -> None:
    table = eda.unseen_patterns(FEATURES)
    row = {(r["split"], r["label"]): r for r in table.to_dicts()}

    assert row[("train", "normal")]["patterns"] == 2
    assert row[("train", "normal")]["unseen"] == 0.0
    assert row[("test", "normal")]["unseen"] == 0.5
    assert row[("test", "anomalous")]["unseen"] == 0.0


def test_pattern_shares_by_split() -> None:
    table = eda.pattern_shares(FEATURES, top=2)

    assert table.columns == ["pattern", "train", "val", "test"]
    assert table.rows() == [
        ("T1x3", pytest.approx(1 / 3), 0.0, 0.5),  # test ties broken by train share
        ("T1x2", 0.0, 0.0, 0.5),
    ]


def test_pattern_shares_fill_a_split_without_normal_sessions() -> None:
    no_normal_test = FEATURES.filter(pl.col("split") != "test")
    assert eda.pattern_shares(no_normal_test)["test"].to_list() == [0.0, 0.0]


def test_false_alarm_patterns() -> None:
    scores = pl.DataFrame(
        {
            "session_id": ["blk_5", "blk_6", "blk_7"],
            "split": ["test", "test", "test"],
            "is_anomaly": [False, False, True],
            "score_iforest": [0.7, 0.9, 0.8],
        },
        schema_overrides={"split": SPLITS},
    )

    table = eda.false_alarm_patterns(FEATURES, scores, "iforest", threshold=0.75)

    assert table.rows() == [("T1x2", 1, 1.0)]  # blk_7 is a real anomaly, blk_5 is below
