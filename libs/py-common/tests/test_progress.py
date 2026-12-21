"""How a progress marker on logs.parsed is told from a log line (ADR 0039)."""

import pytest

from py_common import progress


@pytest.mark.parametrize(
    "headers",
    [
        progress.HEADERS,
        [("kind", "progress")],  # confluent-kafka also takes and gives text
        {"kind": b"progress"},
        [("traceparent", b"00-abc"), ("kind", b"progress")],
    ],
)
def test_a_marker_has_the_kind_header(headers: progress.Headers | dict[str, bytes]) -> None:
    assert progress.is_progress(headers)


@pytest.mark.parametrize(
    "headers",
    [None, [], [("kind", b"line")], [("Kind", b"progress")], [("kind", None)]],
)
def test_anything_else_is_a_log_line(headers: progress.Headers | None) -> None:
    assert not progress.is_progress(headers)
