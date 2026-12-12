"""End to end on a tiny slice of the real HDFS_v1 data (tests/fixtures/hdfs_tiny).

The fixture is cut by scripts/make_hdfs_fixture.py: Loghub HDFS_v1, CC BY 4.0.
"""

from __future__ import annotations

import csv
from pathlib import Path

import polars as pl

from logad.hdfs import parse_log
from logad.sessionize import SplitFractions, sessionize_hdfs

FIXTURE = Path(__file__).parent / "fixtures" / "hdfs_tiny"


def test_fixture_parses_and_sessionizes(tmp_path: Path) -> None:
    with (FIXTURE / "anomaly_label.csv").open(newline="") as f:
        labels = {row["BlockId"]: row["Label"] == "Anomaly" for row in csv.DictReader(f)}

    stats = parse_log(FIXTURE / "HDFS.log", tmp_path / "interim")
    summary = sessionize_hdfs(
        tmp_path / "interim" / "events.parquet",
        FIXTURE / "anomaly_label.csv",
        tmp_path / "processed",
        SplitFractions(train=0.6, val=0.2),
    )

    assert stats.unparsed == 0
    assert stats.lines > 100
    # A handful of templates, not one per line: masking + Drain did their job.
    assert 5 <= stats.templates <= 30

    sessions = pl.read_parquet(tmp_path / "processed" / "sessions.parquet")
    assert dict(zip(sessions["session_id"], sessions["is_anomaly"], strict=True)) == labels
    assert sessions["length"].sum() == stats.lines  # every fixture line names exactly one block
    assert sum(int(s["sessions"]) for s in summary.values()) == len(labels)
