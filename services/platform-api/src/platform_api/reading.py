"""What the read routes share (ADR 0051): keyset pages, time spans, and times in UTC.

- **Keyset pages.** A list comes `limit` rows at a time (50 unless asked, at most 200),
  with `next`: the cursor to pass back as `cursor` for the rows after these, or null
  after the last. The cursor holds the last row's sort key, so the next page starts
  right after that row: an index range, as cheap for the hundredth page as for the
  first, and rows that arrive between two pages do not shift it (with OFFSET, a page
  would show again a row of the page before). A cursor is only a position: not a secret,
  and no permission. One changed by hand gives another page, or 422.
- **Time spans** are [since, until): since included, until not. A time needs its offset
  (2026-12-21T10:00:00Z): one without could be in any zone, so it is refused (422).
- **Times out** are in UTC, whatever the database session's zone.
"""

import base64
import binascii
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import HTTPException, Query, status
from pydantic import AfterValidator, AwareDatetime, TypeAdapter

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


Utc = Annotated[AwareDatetime, AfterValidator(utc)]

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Rows per page")]
Cursor = Annotated[
    str | None,
    Query(max_length=512, description="The `next` of the page before; none: the first page"),
]
Since = Annotated[
    AwareDatetime | None,
    Query(description="From this time, included; with its offset (2026-12-21T10:00:00Z)"),
]
Until = Annotated[AwareDatetime | None, Query(description="To this time, not included")]

type Key = tuple[datetime | str | int, ...]


def encode(key: Key) -> str:
    """The cursor for the rows after the one with this sort key."""
    plain = [value.isoformat() if isinstance(value, datetime) else value for value in key]
    return base64.urlsafe_b64encode(json.dumps(plain).encode()).decode().rstrip("=")


def decode[K](cursor: str, shape: TypeAdapter[K]) -> K:
    """The sort key in a cursor that `encode` made, as `shape` says it is; 422 for any
    other text."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        return shape.validate_json(raw)
    except (binascii.Error, ValueError):  # pydantic's ValidationError is a ValueError
        raise _unprocessable("cursor not valid") from None


def page[R](rows: Sequence[R], limit: int, key: Callable[[R], Key]) -> tuple[list[R], str | None]:
    """The page in `rows`, fetched with `limit + 1`: its rows, and the cursor for the next
    page, or None if no row came after them."""
    if len(rows) <= limit:
        return list(rows), None
    return list(rows[:limit]), encode(key(rows[limit - 1]))


def check_order(since: datetime | None, until: datetime | None) -> None:
    if since is not None and until is not None and since >= until:
        raise _unprocessable("since must be before until")


def span(
    since: datetime | None,
    until: datetime | None,
    *,
    end: datetime,
    default: timedelta,
    longest: timedelta,
) -> tuple[datetime, datetime]:
    """[since, until), with what is not given filled in: until is `end`, and since is
    `default` before until. 422 if since is not before until, or if the span is longer
    than `longest`."""
    until = utc(until or end)
    since = utc(since) if since is not None else until - default
    check_order(since, until)
    if until - since > longest:
        raise _unprocessable(f"at most {longest.days} days at a time")
    return since, until


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)
