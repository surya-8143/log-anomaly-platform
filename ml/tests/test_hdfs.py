"""Tests for reading raw HDFS logs into Parquet."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import polars as pl

from logad.hdfs import block_ids, parse_line, parse_log

LINES = [
    "081109 203615 148 INFO dfs.DataNode$PacketResponder: PacketResponder 1 for block blk_38865049064139660 terminating",
    "081109 203807 222 INFO dfs.DataNode$PacketResponder: PacketResponder 0 for block blk_-6952295868487656571 terminating",
    "081109 204005 35 INFO dfs.FSNamesystem: BLOCK* NameSystem.addStoredBlock: blockMap updated: 10.251.73.220:50010 is added to blk_7128370237687728475 size 67108864",
    "this line is not in the HDFS format",
    "081109 204106 329 WARN dfs.FSDataset: Unexpected error trying to delete block blk_-2 BlockInfo not found in volumeMap.",
    "081110 103024 19 INFO dfs.FSNamesystem: BLOCK* NameSystem.delete: blk_1 is added to invalidSet of 10.0.0.1:50010",
    "081110 103025 19 INFO dfs.FSNamesystem: BLOCK* ask 10.0.0.1:50010 to delete  blk_1 blk_2 blk_-3",
]


def test_parse_line_splits_header_and_content() -> None:
    line = parse_line(LINES[0] + "\r\n")

    assert line is not None
    assert line.timestamp == "081109203615"
    assert line.pid == 148
    assert line.level == "INFO"
    assert line.component == "dfs.DataNode$PacketResponder"
    assert line.content == "PacketResponder 1 for block blk_38865049064139660 terminating"


def test_malformed_line_returns_none() -> None:
    assert parse_line("this line is not in the HDFS format") is None
    assert parse_line("") is None


def test_block_ids_finds_every_block() -> None:
    assert block_ids("ask 10.0.0.1:50010 to delete  blk_1 blk_2 blk_-3") == [
        "blk_1",
        "blk_2",
        "blk_-3",
    ]
    assert block_ids("no block here") == []


def test_block_ids_are_distinct_per_line() -> None:
    assert block_ids("blk_1 replicated to blk_2, then blk_1 again") == ["blk_1", "blk_2"]


def test_parse_log_writes_events_templates_and_stats(tmp_path: Path) -> None:
    log_file = tmp_path / "HDFS.log"
    log_file.write_text("\n".join(LINES) + "\n")

    stats = parse_log(log_file, tmp_path / "out", batch_size=2)  # small batches: several flushes

    assert (stats.lines, stats.parsed, stats.unparsed) == (7, 6, 1)
    events = pl.read_parquet(tmp_path / "out" / "events.parquet")
    templates = pl.read_parquet(tmp_path / "out" / "templates.parquet")

    assert events.height == 6
    assert events["line_id"].to_list() == [0, 1, 2, 4, 5, 6]  # the malformed line 3 is skipped
    assert events["timestamp"][0] == datetime(2008, 11, 9, 20, 36, 15)
    assert events["level"].to_list().count("WARN") == 1
    assert events["block_ids"][5].to_list() == ["blk_1", "blk_2", "blk_-3"]

    # The two "PacketResponder ... terminating" lines share one template.
    assert events["template_id"][0] == events["template_id"][1]
    assert set(events["template_id"]) == set(templates["template_id"])
    assert templates["occurrences"].sum() == 6
    assert stats.templates == templates.height

    saved = json.loads((tmp_path / "out" / "parse_stats.json").read_text())
    assert saved["unparsed"] == 1


def test_parse_log_max_lines(tmp_path: Path) -> None:
    log_file = tmp_path / "HDFS.log"
    log_file.write_text("\n".join(LINES) + "\n")

    stats = parse_log(log_file, tmp_path / "out", max_lines=2)

    assert stats.lines == 2
    assert pl.read_parquet(tmp_path / "out" / "events.parquet").height == 2
