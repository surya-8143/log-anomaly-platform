"""Keyset cursors, pages and time spans, as every read route uses them (reading.py)."""

import re
from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from pydantic import AwareDatetime, TypeAdapter

from platform_api.reading import decode, encode, page, span

KEY = TypeAdapter(tuple[AwareDatetime, str])
T = datetime(2026, 12, 21, 10, 0, 0, 123456, tzinfo=UTC)
HOUR = timedelta(hours=1)
WEEK = timedelta(days=7)


def test_a_cursor_gives_back_the_key_it_was_made_from_to_the_microsecond() -> None:
    assert decode(encode((T, "a1")), KEY) == (T, "a1")


def test_a_cursor_needs_no_escaping_in_a_url() -> None:
    assert re.fullmatch(r"[A-Za-z0-9_-]+", encode((T, "a/b+c?&=")))


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "not a cursor",
        "%%%",
        encode((T,)),  # another list's key
        encode((T, "a1", 3)),
        encode(("yesterday", "a1")),
        encode((T.replace(tzinfo=None), "a1")),  # a time with no zone
        encode((T, 7)),
    ],
)
def test_a_cursor_not_made_for_this_list_is_refused(cursor: str) -> None:
    with pytest.raises(HTTPException) as refused:
        decode(cursor, KEY)
    assert (refused.value.status_code, refused.value.detail) == (422, "cursor not valid")


def test_a_page_has_a_next_cursor_only_when_a_row_came_after_it() -> None:
    rows = [(T, "c"), (T, "b"), (T, "a")]  # fetched with limit + 1
    assert page(rows, 3, lambda row: row) == (rows, None)
    found, after = page(rows, 2, lambda row: row)
    assert found == rows[:2]
    assert after is not None
    assert decode(after, KEY) == (T, "b")  # the last row shown


def test_a_span_not_asked_for_is_the_default_up_to_the_end_given() -> None:
    assert span(None, None, end=T, default=HOUR, longest=WEEK) == (T - HOUR, T)


def test_since_alone_runs_to_the_end_and_until_alone_goes_back_the_default() -> None:
    since = T - timedelta(days=2)
    assert span(since, None, end=T, default=HOUR, longest=WEEK) == (since, T)
    until = T - timedelta(days=2)
    assert span(None, until, end=T, default=HOUR, longest=WEEK) == (until - HOUR, until)


def test_a_span_comes_back_in_utc() -> None:
    india = timezone(timedelta(hours=5, minutes=30))
    since, until = span(
        T.astimezone(india), (T + HOUR).astimezone(india), end=T, default=HOUR, longest=WEEK
    )
    assert (since, until) == (T, T + HOUR)
    assert since.tzinfo == UTC
    assert until.tzinfo == UTC


@pytest.mark.parametrize(
    ("since", "until", "detail"),
    [
        (T, T, "since must be before until"),
        (T + HOUR, T, "since must be before until"),
        (T - WEEK - timedelta(microseconds=1), T, "at most 7 days at a time"),
    ],
)
def test_a_span_backwards_or_too_long_is_refused(
    since: datetime, until: datetime, detail: str
) -> None:
    with pytest.raises(HTTPException) as refused:
        span(since, until, end=T, default=HOUR, longest=WEEK)
    assert (refused.value.status_code, refused.value.detail) == (422, detail)


def test_a_span_exactly_as_long_as_allowed_is_fine() -> None:
    assert span(T - WEEK, T, end=T, default=HOUR, longest=WEEK) == (T - WEEK, T)
