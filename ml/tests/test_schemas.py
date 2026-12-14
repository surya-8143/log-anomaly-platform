"""Tests for the Parquet data contracts (logad.schemas).

Two halves: the files the pipeline writes for the tiny fixture meet their
contracts (as Polars reads them back), and each rule rejects a table that
breaks it.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pandera.errors
import pandera.polars as pa
import polars as pl
import pytest

from logad.features import featurize_hdfs
from logad.hdfs import parse_log
from logad.schemas import EVENTS, FEATURES, SCORES, SESSIONS, SPLITS, TEMPLATES, validated
from logad.sessionize import SplitFractions, sessionize_hdfs

FIXTURE = Path(__file__).parent / "fixtures" / "hdfs_tiny"


@pytest.fixture(scope="module")
def outputs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, pl.DataFrame]:
    """Parse, sessionize and featurize the fixture once; read every output back."""
    out = tmp_path_factory.mktemp("pipeline")
    parse_log(FIXTURE / "HDFS.log", out)
    sessionize_hdfs(
        out / "events.parquet", FIXTURE / "anomaly_label.csv", out, SplitFractions(0.6, 0.2)
    )
    featurize_hdfs(out / "sessions.parquet", out)
    names = ["events", "templates", "sessions", "features"]
    return {name: pl.read_parquet(out / f"{name}.parquet") for name in names}


def scores() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "session_id": ["blk_1", "blk_2", "blk_3"],
            "split": ["val", "val", "test"],
            "is_anomaly": [False, True, False],
            "score_pca": [0.1, 9.5, 0.3],
            "score_iforest": [0.40, 0.71, 0.45],
        },
        schema_overrides={"split": SPLITS},
    )


@pytest.mark.parametrize(
    ("name", "schema"),
    [("events", EVENTS), ("templates", TEMPLATES), ("sessions", SESSIONS), ("features", FEATURES)],
)
def test_pipeline_outputs_meet_their_contracts(
    outputs: dict[str, pl.DataFrame], name: str, schema: pa.DataFrameSchema
) -> None:
    frame = outputs[name]
    assert frame.height > 0
    assert validated(schema, frame) is not None


def test_scores_meet_their_contract() -> None:
    validated(SCORES, scores())


Break = Callable[[pl.DataFrame], pl.DataFrame]


def _swap_first_split(frame: pl.DataFrame) -> pl.DataFrame:
    # The earliest session moves from train to val: val now starts before train ends.
    first = frame.sort("start")["session_id"][0]
    return frame.with_columns(
        split=pl.when(pl.col("session_id") == first)
        .then(pl.lit("val"))
        .otherwise(pl.col("split"))
        .cast(SPLITS)
    )


BREAKS: list[tuple[str, pa.DataFrameSchema, Break, str]] = [
    (
        "events",
        EVENTS,
        lambda f: f.with_columns(block_ids=pl.lit(["block7"], dtype=pl.List(pl.String))),
        "block IDs are blk_<n>",
    ),
    ("events", EVENTS, lambda f: f.with_columns(level=pl.lit("info")), "str_matches"),
    ("events", EVENTS, lambda f: f.with_columns(template_id=pl.lit(0, pl.UInt32)), "greater_than"),
    ("events", EVENTS, lambda f: f.with_columns(line_id=pl.lit(1, pl.UInt32)), "unique"),
    ("events", EVENTS, lambda f: f.with_columns(extra=pl.lit(1)), "extra"),
    (
        "templates",
        TEMPLATES,
        lambda f: f.with_columns(occurrences=pl.lit(0, pl.UInt64)),
        "greater_than",
    ),
    (
        "sessions",
        SESSIONS,
        lambda f: f.with_columns(length=pl.col("length") + 1),
        "length == number of template IDs",
    ),
    (
        "sessions",
        SESSIONS,
        lambda f: f.with_columns(start=pl.col("end") + pl.duration(seconds=1)),
        "start <= end",
    ),
    ("sessions", SESSIONS, _swap_first_split, "train, then val, then test in time"),
    ("sessions", SESSIONS, lambda f: f.with_columns(session_id=pl.lit("blk_1")), "unique"),
    ("sessions", SESSIONS, lambda f: f.with_columns(session_id=pl.lit("block 1")), "str_matches"),
    ("sessions", SESSIONS, lambda f: f.with_columns(split=pl.lit("train")), "dtype"),
    ("features", FEATURES, lambda f: f.with_columns(length=pl.lit(3, pl.UInt32)), "length"),
    ("features", FEATURES, lambda f: f.with_columns(pl.col("T1").cast(pl.Int64)), "dtype"),
]


@pytest.mark.parametrize(
    ("name", "schema", "break_it", "message"),
    BREAKS,
    ids=[f"{name}-{message}" for name, _, _, message in BREAKS],
)
def test_contract_rejects_a_broken_table(
    outputs: dict[str, pl.DataFrame],
    name: str,
    schema: pa.DataFrameSchema,
    break_it: Break,
    message: str,
) -> None:
    with pytest.raises(pandera.errors.SchemaErrors, match=message):
        validated(schema, break_it(outputs[name]))


@pytest.mark.parametrize(
    ("break_it", "message"),
    [
        (lambda f: f.with_columns(score_pca=pl.lit(float("nan"))), "finite"),
        (lambda f: f.with_columns(split=pl.lit("train", SPLITS)), "isin"),
        (lambda f: f.with_columns(score_pca=pl.col("score_pca").cast(pl.Float32)), "dtype"),
    ],
)
def test_scores_contract_rejects_a_broken_table(break_it: Break, message: str) -> None:
    with pytest.raises(pandera.errors.SchemaErrors, match=message):
        validated(SCORES, break_it(scores()))


def test_a_failing_stage_writes_nothing(tmp_path: Path) -> None:
    # Validation runs before the write, so a broken table never reaches disk.
    events = pl.DataFrame(
        {
            "line_id": [0, 1],
            "timestamp": [None, None],
            "template_id": [1, 1],
            "block_ids": [["blk_1"], ["blk_1"]],
        },
        schema={
            "line_id": pl.UInt32,
            "timestamp": pl.Datetime("ms"),
            "template_id": pl.UInt32,
            "block_ids": pl.List(pl.String),
        },
    )
    events.write_parquet(tmp_path / "events.parquet")
    (tmp_path / "labels.csv").write_text("BlockId,Label\nblk_1,Normal\n")

    with pytest.raises(pandera.errors.SchemaErrors, match="null"):
        sessionize_hdfs(
            tmp_path / "events.parquet",
            tmp_path / "labels.csv",
            tmp_path / "out",
            SplitFractions(0.6, 0.2),
        )
    assert not (tmp_path / "out" / "sessions.parquet").exists()
