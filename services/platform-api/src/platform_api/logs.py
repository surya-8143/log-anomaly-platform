"""Log lines (ADR 0052): GET /api/logs, the search of the Live Logs page and of a trace's
lines, and the LogLine every route shows.

- **Full text** (`q`): what a person types, read by Postgres's `websearch_to_tsquery`:
  words (all of them), `"a phrase"`, `or`, `-word`. Words match whole and in any case,
  never by stem: `declined` finds "Payment DECLINED", not "decline". The search spells
  log-ingestor's index expression exactly (ADR 0050), so that the index serves it.
- **Filters:** service, severities (one or more), trace, template, and a span.
- **Order:** the newest first, or the oldest first (`order=oldest`: a trace from its
  first line). Two lines of one microsecond come by ID. Keyset pages, as every list
  (reading.py), on (time, event_id). The cursor also bounds the time on its own, so that
  Postgres skips the days the page cannot reach.
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import ColumnElement, Select, func, literal_column, select, tuple_

from platform_api.auth import Needs, signed_in
from platform_api.config import PREFIX
from platform_api.reading import (
    DEFAULT_LIMIT,
    Cursor,
    Limit,
    Since,
    Until,
    Utc,
    check_order,
    decode,
    page,
)
from platform_api.sources import log_events

router = APIRouter(prefix=PREFIX, tags=["logs"], dependencies=[Depends(signed_in)])

Severity = Literal["debug", "info", "warn", "error", "fatal"]
Order = Literal["newest", "oldest"]
MAX_QUERY = 200  # characters a search may have
_AFTER = TypeAdapter(tuple[Utc, str])
# log-ingestor's index is on to_tsvector('simple'::regconfig, message): a search must
# say the same, with the configuration as a constant, not as a bound value.
_SIMPLE: ColumnElement[str] = literal_column("'simple'::regconfig")

# What a LogLine is made of, for a query's select().
COLUMNS = (
    log_events.c.time,
    log_events.c.event_id,
    log_events.c.service,
    log_events.c.severity,
    log_events.c.template_id,
    log_events.c.message,
    log_events.c.attributes,
    log_events.c.trace_id,
    log_events.c.span_id,
)
# In time order; two lines of one microsecond, by ID.
IN_ORDER = (log_events.c.time, log_events.c.event_id)


class LogLine(BaseModel):
    time: Utc = Field(description="When the service wrote it")
    event_id: str
    service: str
    severity: str | None = Field(description="debug, info, warn, error or fatal; null: not JSON")
    template_id: int
    message: str
    attributes: dict[str, Any] = Field(description="Its other fields: route, status_code, ...")
    trace_id: str | None
    span_id: str | None


class LogPage(BaseModel):
    items: list[LogLine]
    next: str | None


def matches(typed: str) -> ColumnElement[bool]:
    """The lines whose message has what was typed (ADR 0050's expression)."""
    words = func.to_tsvector(_SIMPLE, log_events.c.message)
    return words.bool_op("@@")(func.websearch_to_tsquery(_SIMPLE, typed))


def search(
    *,
    q: str | None = None,
    service: str | None = None,
    severity: list[Severity] | None = None,
    trace_id: str | None = None,
    template_id: int | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    order: Order = "newest",
    after: tuple[datetime, str] | None = None,
    limit: int = DEFAULT_LIMIT,
) -> Select[Any]:
    """The query for one page: `limit + 1` lines, after the line `after` if given."""
    newest = order == "newest"
    query = (
        select(*COLUMNS)
        .order_by(*(column.desc() if newest else column for column in IN_ORDER))
        .limit(limit + 1)
    )
    if q is not None:
        query = query.where(matches(q))
    if service is not None:
        query = query.where(log_events.c.service == service)
    if severity:
        query = query.where(log_events.c.severity.in_(severity))
    if trace_id is not None:
        query = query.where(log_events.c.trace_id == trace_id)
    if template_id is not None:
        query = query.where(log_events.c.template_id == template_id)
    if since is not None:
        query = query.where(log_events.c.time >= since)
    if until is not None:
        query = query.where(log_events.c.time < until)
    if after is not None:
        time, event_id = after
        key, last = tuple_(*IN_ORDER), tuple_(time, event_id)
        if newest:  # the plain bound lets Postgres skip later days' partitions
            query = query.where(log_events.c.time <= time, key < last)
        else:
            query = query.where(log_events.c.time >= time, key > last)
    return query


@router.get("/logs")
def search_logs(
    needs: Needs,
    q: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=MAX_QUERY,
            description='Words in the message: all of them, "a phrase", or, -word',
        ),
    ] = None,
    service: Annotated[str | None, Query(max_length=64)] = None,
    severity: Annotated[list[Severity] | None, Query(description="One or more")] = None,
    trace_id: Annotated[str | None, Query(max_length=32)] = None,
    template_id: Annotated[int | None, Query(ge=0)] = None,
    since: Since = None,
    until: Until = None,
    order: Order = "newest",
    cursor: Cursor = None,
    limit: Limit = DEFAULT_LIMIT,
) -> LogPage:
    check_order(since, until)
    query = search(
        q=q,
        service=service,
        severity=severity,
        trace_id=trace_id,
        template_id=template_id,
        since=since,
        until=until,
        order=order,
        after=None if cursor is None else decode(cursor, _AFTER),
        limit=limit,
    )
    with needs.engine.connect() as connection:
        rows = connection.execute(query).mappings().all()
    found, after = page(rows, limit, lambda row: (row["time"], row["event_id"]))
    return LogPage(items=[LogLine.model_validate(dict(row)) for row in found], next=after)
