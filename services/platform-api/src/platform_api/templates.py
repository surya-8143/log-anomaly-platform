"""The catalog of log templates (ADR 0051): GET /api/templates, every pattern log-ingestor's
parser learned, in the order it learned them (by ID), with when each first appeared and
how many lines it had in a span: the 24 hours up to the newest log line unless asked,
at most 7 days.

A page's counts come from the (template_id, time) index of log_events, one index range
per template, so they cost the same however many days are stored.
"""

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import func, select

from platform_api.auth import Needs, signed_in
from platform_api.config import PREFIX
from platform_api.reading import (
    DEFAULT_LIMIT,
    Cursor,
    Limit,
    Since,
    Until,
    Utc,
    decode,
    page,
    span,
)
from platform_api.sources import log_events, log_templates

router = APIRouter(prefix=PREFIX, tags=["templates"], dependencies=[Depends(signed_in)])

DEFAULT_SPAN = timedelta(days=1)
LONGEST_SPAN = timedelta(days=7)
_AFTER = TypeAdapter(tuple[int])


class Template(BaseModel):
    template_id: int
    template: str = Field(description="The pattern, with <*> where its lines differ")
    first_seen: Utc
    updated_at: Utc = Field(description="When the parser last widened the pattern")
    lines: int = Field(description="Its lines in the span")


class TemplatePage(BaseModel):
    since: Utc
    until: Utc
    items: list[Template]
    next: str | None


@router.get("/templates")
def list_templates(
    needs: Needs,
    since: Since = None,
    until: Until = None,
    cursor: Cursor = None,
    limit: Limit = DEFAULT_LIMIT,
) -> TemplatePage:
    with needs.engine.connect() as connection:
        newest: datetime | None = connection.scalar(select(func.max(log_events.c.time)))
        # The end of the newest line's minute: the span holds that line.
        end = needs.now() if newest is None else _next_minute(newest)
        since, until = span(since, until, end=end, default=DEFAULT_SPAN, longest=LONGEST_SPAN)
        lines = (
            select(func.count())
            .select_from(log_events)
            .where(
                log_events.c.template_id == log_templates.c.template_id,
                log_events.c.time >= since,
                log_events.c.time < until,
            )
            .correlate(log_templates)
            .scalar_subquery()
            .label("lines")
        )
        query = select(log_templates, lines).order_by(log_templates.c.template_id).limit(limit + 1)
        if cursor is not None:
            (template_id,) = decode(cursor, _AFTER)
            query = query.where(log_templates.c.template_id > template_id)
        rows = connection.execute(query).mappings().all()
    found, after = page(rows, limit, lambda row: (row["template_id"],))
    return TemplatePage(
        since=since,
        until=until,
        items=[Template.model_validate(dict(row)) for row in found],
        next=after,
    )


def _next_minute(time: datetime) -> datetime:
    return time.replace(second=0, microsecond=0) + timedelta(minutes=1)
