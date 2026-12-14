"""Loghub HDFS_v1: read the raw log, parse every line, and write Parquet.

A raw line looks like::

    081109 203615 148 INFO dfs.DataNode$PacketResponder: Received block blk_38 of size 91
    <date> <time> <pid> <level> <component>: <content>

Outputs (in ``out_dir``):

- ``events.parquet``: one row per line (line_id, timestamp, pid, level,
  component, template_id, block_ids). The template text lives in its own file
  because Drain may still generalise a template late in the pass.
- ``templates.parquet``: template_id, template, occurrences.
- ``parse_stats.json``: line counts, template count, speed.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from logad.files import write_json
from logad.parsing import TemplateParser
from logad.schemas import EVENTS, TEMPLATES, validated

log = logging.getLogger(__name__)

HEADER = re.compile(
    r"(?P<date>\d{6}) (?P<time>\d{6}) (?P<pid>\d+) (?P<level>[A-Z]+) "
    r"(?P<component>[^:\s]+): (?P<content>.*)"
)
BLOCK_ID = re.compile(r"blk_-?\d+")

EVENTS_SCHEMA = pa.schema(
    [
        ("line_id", pa.uint32()),
        ("timestamp", pa.timestamp("s")),
        ("pid", pa.uint32()),
        ("level", pa.string()),
        ("component", pa.string()),
        ("template_id", pa.uint32()),
        ("block_ids", pa.list_(pa.string())),
    ]
)
TEMPLATES_SCHEMA = pa.schema(
    [("template_id", pa.uint32()), ("template", pa.string()), ("occurrences", pa.uint64())]
)


@dataclass(frozen=True)
class HdfsLine:
    timestamp: str  # "yymmddHHMMSS", converted to a datetime in bulk
    pid: int
    level: str
    component: str
    content: str


@dataclass(frozen=True)
class ParseStats:
    lines: int
    parsed: int
    unparsed: int
    templates: int
    seconds: float
    lines_per_second: float


def parse_line(line: str) -> HdfsLine | None:
    """Split one raw line into header fields and content. None if it is malformed."""
    match = HEADER.fullmatch(line.rstrip("\r\n"))
    if match is None:
        return None
    return HdfsLine(
        timestamp=match["date"] + match["time"],
        pid=int(match["pid"]),
        level=match["level"],
        component=match["component"],
        content=match["content"],
    )


def block_ids(content: str) -> list[str]:
    """The distinct block IDs a message mentions, in order of appearance.

    Most lines mention one block; deletions can list several. A block named twice
    in one line still gets that line only once in its session.
    """
    return list(dict.fromkeys(BLOCK_ID.findall(content)))


class _BatchWriter:
    """Collects rows in Python lists and writes them to Parquet in large batches."""

    def __init__(self, path: Path) -> None:
        self._writer = pq.ParquetWriter(path, EVENTS_SCHEMA, compression="zstd")
        self._reset()

    def _reset(self) -> None:
        self.rows: dict[str, list[object]] = {name: [] for name in EVENTS_SCHEMA.names}

    def add(self, line_id: int, line: HdfsLine, template_id: int) -> None:
        self.rows["line_id"].append(line_id)
        self.rows["timestamp"].append(line.timestamp)
        self.rows["pid"].append(line.pid)
        self.rows["level"].append(line.level)
        self.rows["component"].append(line.component)
        self.rows["template_id"].append(template_id)
        self.rows["block_ids"].append(block_ids(line.content))

    def __len__(self) -> int:
        return len(self.rows["line_id"])

    def flush(self) -> None:
        if not len(self):
            return
        # Parsing 500k timestamps at once in Polars (Rust) is much faster than strptime per line.
        timestamps = pl.Series(self.rows["timestamp"]).str.strptime(
            pl.Datetime("us"), "%y%m%d%H%M%S"
        )
        columns = {**self.rows, "timestamp": timestamps.to_arrow()}
        table = pa.table(columns, schema=EVENTS_SCHEMA)
        validated(EVENTS, pl.DataFrame(table))  # line_id is unique per batch; it only grows
        self._writer.write_table(table)
        self._reset()

    def close(self) -> None:
        self.flush()
        self._writer.close()


def _read_lines(path: Path, max_lines: int | None) -> Iterator[tuple[int, str]]:
    with path.open(encoding="utf-8", errors="replace") as f:
        for line_id, line in enumerate(f):
            if max_lines is not None and line_id >= max_lines:
                return
            yield line_id, line


def parse_log(
    log_path: Path,
    out_dir: Path,
    parser: TemplateParser | None = None,
    *,
    batch_size: int = 500_000,
    max_lines: int | None = None,
) -> ParseStats:
    """Parse a raw HDFS log into ``events.parquet`` and ``templates.parquet``."""
    parser = parser or TemplateParser()
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    lines = unparsed = 0

    writer = _BatchWriter(out_dir / "events.parquet")
    try:
        for line_id, raw in _read_lines(log_path, max_lines):
            lines += 1
            line = parse_line(raw)
            if line is None:
                unparsed += 1
                if unparsed <= 5:
                    log.warning("line %d does not match the HDFS format: %r", line_id, raw[:200])
                continue
            writer.add(line_id, line, parser.add(line.content))
            if len(writer) >= batch_size:
                writer.flush()
                log.info(
                    "parsed %s lines, %d templates so far", f"{lines:,}", len(parser.templates())
                )
    finally:
        writer.close()

    templates = parser.templates()
    table = pa.table(
        {
            "template_id": [t.template_id for t in templates],
            "template": [t.template for t in templates],
            "occurrences": [t.occurrences for t in templates],
        },
        schema=TEMPLATES_SCHEMA,
    )
    validated(TEMPLATES, pl.DataFrame(table))
    pq.write_table(table, out_dir / "templates.parquet")

    seconds = time.perf_counter() - started
    stats = ParseStats(
        lines=lines,
        parsed=lines - unparsed,
        unparsed=unparsed,
        templates=len(templates),
        seconds=round(seconds, 2),
        lines_per_second=round(lines / seconds) if seconds else 0.0,
    )
    write_json(out_dir / "parse_stats.json", asdict(stats))
    return stats
