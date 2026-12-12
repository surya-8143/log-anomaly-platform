"""Check our parsing against Loghub's reference events for HDFS_v1, line by line.

Loghub ships ``Event_traces.csv`` with each block's reference event sequence
(E1..E29) and ``HDFS.log_templates.csv`` with the reference templates. Our
sessions hold the same lines in the same order, so pairing the two sequences
position by position labels every line with (our template, reference event).

Metrics:

- **Grouping accuracy (GA)** (Zhu et al., "Tools and Benchmarks for Automated
  Log Parsing", ICSE-SEIP 2019): the share of lines whose template groups
  exactly the same lines as one reference event (no merge, no split).
- **Merges:** templates that mix lines of several reference events. These are
  the dangerous errors for anomaly detection: a rare failure event hidden inside
  a common normal template.
- **Splits:** reference events spread over several of our templates. Usually
  harmless (finer than the reference), but they add features.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

import polars as pl


@dataclass(frozen=True)
class Mixed:
    """One template that spans several events, or one event spread over several templates."""

    key: str  # our template ID, or the reference event ID
    text: str  # its template text
    parts: dict[str, int]  # the other side's IDs -> line counts


@dataclass(frozen=True)
class ParseCheck:
    sessions_compared: int
    sessions_length_mismatch: int
    lines_compared: int
    our_templates: int
    reference_events: int
    grouping_accuracy: float
    merges: list[Mixed] = field(default_factory=list)
    splits: list[Mixed] = field(default_factory=list)


def load_reference_traces(path: Path) -> pl.DataFrame:
    """Event_traces.csv -> (session_id, ref_events: list of "E5", "E22", ...)."""
    traces = pl.read_csv(
        path, columns=["BlockId", "Features"], schema_overrides={"Features": pl.String}
    )
    return traces.select(
        pl.col("BlockId").alias("session_id"),
        pl.col("Features").str.strip_chars("[]").str.split(",").alias("ref_events"),
    )


def load_reference_templates(path: Path) -> dict[str, str]:
    """HDFS.log_templates.csv -> {"E1": "[*]Adding an already existing block[*]", ...}."""
    templates = pl.read_csv(path)
    return dict(zip(templates["EventId"], templates["EventTemplate"], strict=True))


def compare_with_reference(
    sessions: pl.DataFrame,
    templates: pl.DataFrame,
    reference_traces: pl.DataFrame,
    reference_templates: dict[str, str],
) -> ParseCheck:
    joined = sessions.select("session_id", "template_ids").join(
        reference_traces, on="session_id", how="inner"
    )
    same_length = joined.filter(
        pl.col("template_ids").list.len() == pl.col("ref_events").list.len()
    )
    pairs = (
        same_length.explode("template_ids", "ref_events")
        .rename({"template_ids": "template_id", "ref_events": "event_id"})
        .group_by("template_id", "event_id")
        .agg(lines=pl.len())
    )
    total = int(pairs["lines"].sum())

    # A template and an event are an exact match when each maps only to the other.
    events_per_template = pairs.group_by("template_id").agg(n_events=pl.len())
    templates_per_event = pairs.group_by("event_id").agg(n_templates=pl.len())
    exact = (
        pairs.join(events_per_template, on="template_id")
        .join(templates_per_event, on="event_id")
        .filter((pl.col("n_events") == 1) & (pl.col("n_templates") == 1))
    )

    template_text = dict(zip(templates["template_id"], templates["template"], strict=True))
    merges = [
        Mixed(
            key=str(group["template_id"][0]),
            text=template_text.get(group["template_id"][0], "?"),
            parts=dict(zip(group["event_id"], group["lines"], strict=True)),
        )
        for group in pairs.join(
            events_per_template.filter(pl.col("n_events") > 1), on="template_id"
        )
        .sort("lines", descending=True)
        .partition_by("template_id", maintain_order=True)
    ]
    splits = [
        Mixed(
            key=group["event_id"][0],
            text=reference_templates.get(group["event_id"][0], "?"),
            parts={str(t): n for t, n in zip(group["template_id"], group["lines"], strict=True)},
        )
        for group in pairs.join(
            templates_per_event.filter(pl.col("n_templates") > 1), on="event_id"
        )
        .sort("lines", descending=True)
        .partition_by("event_id", maintain_order=True)
    ]

    return ParseCheck(
        sessions_compared=same_length.height,
        sessions_length_mismatch=joined.height - same_length.height,
        lines_compared=total,
        our_templates=pairs["template_id"].n_unique(),
        reference_events=pairs["event_id"].n_unique(),
        grouping_accuracy=round(int(exact["lines"].sum()) / total, 6) if total else 0.0,
        merges=merges,
        splits=splits,
    )


def check_hdfs_parsing(
    sessions_path: Path, templates_path: Path, preprocessed_dir: Path, out_path: Path
) -> ParseCheck:
    """Run the comparison on the pipeline outputs and save it as JSON."""
    check = compare_with_reference(
        pl.read_parquet(sessions_path, columns=["session_id", "template_ids"]),
        pl.read_parquet(templates_path),
        load_reference_traces(preprocessed_dir / "Event_traces.csv"),
        load_reference_templates(preprocessed_dir / "HDFS.log_templates.csv"),
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(asdict(check), indent=2) + "\n")
    return check
