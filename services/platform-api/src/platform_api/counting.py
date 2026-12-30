"""Lines by template over a span, from log-ingestor's counts per minute (ADR 0077).

`log_counts` holds how many lines each UTC minute has, by service and template. A span's
whole minutes are summed from it. What lies outside them, at most a minute at each edge,
is counted line by line from `log_events`. So the count is exact, and it costs about the
same however busy the span was: a day is 1,440 minutes, whatever its traffic.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Integer, Select, cast, func, select, union_all

from platform_api.sources import log_counts, log_events

_MINUTE = timedelta(minutes=1)


def lines_by_template(
    since: datetime,
    until: datetime,
    *,
    services: Sequence[str] | None = None,
    template_ids: Sequence[int] | None = None,
) -> Select[Any, int]:
    """Rows (template_id, lines): each template's lines in [since, until), counting only
    `services` and `template_ids` if given. A template with no lines has no row."""
    first, end = _ceil(since), _floor(until)
    if first < end:  # whole minutes from the counts, the edges line by line
        minutes = [(first, end)]
        edges = [(start, stop) for start, stop in ((since, first), (end, until)) if start < stop]
    else:  # no whole minute inside
        minutes, edges = [], [(since, until)]

    parts: list[Select[Any, int]] = []
    for start, stop in minutes:
        counted = select(log_counts.c.template_id, log_counts.c.lines).where(
            log_counts.c.minute >= start, log_counts.c.minute < stop
        )
        if services is not None:
            counted = counted.where(log_counts.c.service.in_(services))
        if template_ids is not None:
            counted = counted.where(log_counts.c.template_id.in_(template_ids))
        parts.append(counted)
    for start, stop in edges:
        lines = (
            select(log_events.c.template_id, cast(func.count(), Integer).label("lines"))
            .where(log_events.c.time >= start, log_events.c.time < stop)
            .group_by(log_events.c.template_id)
        )
        if services is not None:
            lines = lines.where(log_events.c.service.in_(services))
        if template_ids is not None:
            lines = lines.where(log_events.c.template_id.in_(template_ids))
        parts.append(lines)

    both = (union_all(*parts) if len(parts) > 1 else parts[0]).subquery()
    return select(both.c.template_id, func.sum(both.c.lines).label("lines")).group_by(
        both.c.template_id
    )


def _floor(time: datetime) -> datetime:
    """The start of the UTC minute `time` is in."""
    return time.astimezone(UTC).replace(second=0, microsecond=0)


def _ceil(time: datetime) -> datetime:
    """The first minute's start at or after `time`."""
    floor = _floor(time)
    return floor if floor == time else floor + _MINUTE
