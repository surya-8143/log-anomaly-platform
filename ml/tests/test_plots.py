"""Tests for the figure helpers."""

from __future__ import annotations

import pytest

from logad.plots import _row_major


@pytest.mark.parametrize(
    ("count", "columns", "expected"),
    [
        (6, 3, [0, 3, 1, 4, 2, 5]),  # 5 models + "chosen threshold": two full rows
        (5, 3, [0, 3, 1, 4, 2]),  # matplotlib gives the first columns the extra entry
        (4, 4, [0, 1, 2, 3]),  # one row: nothing moves
    ],
)
def test_legend_entries_read_row_by_row(count: int, columns: int, expected: list[int]) -> None:
    assert _row_major(list(range(count)), columns) == expected
