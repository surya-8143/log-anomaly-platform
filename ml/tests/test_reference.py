"""Tests for the line-by-line comparison with Loghub's reference events."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from logad.reference import compare_with_reference, load_reference_traces


@pytest.fixture
def templates() -> pl.DataFrame:
    return pl.DataFrame(
        {"template_id": [1, 2, 3, 4, 5], "template": ["one", "two", "three", "four", "five"]},
        schema={"template_id": pl.UInt32, "template": pl.String},
    )


def test_exact_merge_split_and_mismatch(templates: pl.DataFrame) -> None:
    sessions = pl.DataFrame(
        {
            "session_id": ["blk_a", "blk_b", "blk_c", "blk_d"],
            "template_ids": [[1, 2, 1], [3, 2], [4, 5], [1]],
        },
        schema={"session_id": pl.String, "template_ids": pl.List(pl.UInt32)},
    )
    reference = pl.DataFrame(
        {
            "session_id": ["blk_a", "blk_b", "blk_c", "blk_d"],
            "ref_events": [
                ["E1", "E2", "E1"],  # template 1 <-> E1: exact
                ["E3", "E4"],  # template 2 is E2 in blk_a but E4 here: a merge
                ["E5", "E5"],  # E5 is spread over templates 4 and 5: a split
                ["E1", "E1"],  # different length: not compared
            ],
        }
    )

    check = compare_with_reference(sessions, templates, reference, {"E5": "[*]five[*]"})

    assert check.sessions_compared == 3
    assert check.sessions_length_mismatch == 1
    assert check.lines_compared == 7
    # Exact lines: template 1 (2 lines) and template 3 (1 line) -> 3 of 7.
    assert check.grouping_accuracy == pytest.approx(3 / 7, abs=1e-6)
    [merge] = check.merges
    assert (merge.key, merge.text, merge.parts) == ("2", "two", {"E2": 1, "E4": 1})
    [split] = check.splits
    assert (split.key, split.text, split.parts) == ("E5", "[*]five[*]", {"4": 1, "5": 1})


def test_perfect_parse_has_accuracy_one(templates: pl.DataFrame) -> None:
    sessions = pl.DataFrame(
        {"session_id": ["blk_a"], "template_ids": [[1, 2, 2]]},
        schema={"session_id": pl.String, "template_ids": pl.List(pl.UInt32)},
    )
    reference = pl.DataFrame({"session_id": ["blk_a"], "ref_events": [["E1", "E2", "E2"]]})

    check = compare_with_reference(sessions, templates, reference, {})

    assert check.grouping_accuracy == 1.0
    assert check.merges == []
    assert check.splits == []


def test_load_reference_traces(tmp_path: Path) -> None:
    path = tmp_path / "Event_traces.csv"
    path.write_text(
        "BlockId,Label,Type,Features,TimeInterval,Latency\n"
        'blk_-1,Success,,"[E5,E22,E5]","[0.0, 1.0]",3\n'
        'blk_2,Fail,21,"[E5]","[0.0]",0\n'
    )

    traces = load_reference_traces(path)

    assert traces.to_dicts() == [
        {"session_id": "blk_-1", "ref_events": ["E5", "E22", "E5"]},
        {"session_id": "blk_2", "ref_events": ["E5"]},
    ]
