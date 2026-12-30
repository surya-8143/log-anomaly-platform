"""Lines by template over a span (counting.py, ADR 0077): log-ingestor's counts per minute
plus the span's edges, counted line by line, give exactly what counting every line gives;
a span of whole minutes reads no line at all. And an incident's error lines come from
log-ingestor's index of error lines."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from itertools import combinations
from typing import Any

import pytest
from sqlalchemy import ClauseElement, Engine, Select, func, select
from sqlalchemy.dialects import postgresql

from api_testing import Rows, at, line
from ingestor_testing import Database
from platform_api.counting import lines_by_template
from platform_api.incidents import error_lines
from platform_api.sources import log_events

POSTGRES = postgresql.dialect()  # type: ignore[no-untyped-call]
MICROSECOND = timedelta(microseconds=1)
DAY = timedelta(days=1)

# Lines on a minute's first moment and its last microsecond, inside minutes, and a day on.
TIMES = [
    at(0),
    at(0) + MICROSECOND,
    at(0.5),
    at(1) - MICROSECOND,
    at(1),
    at(1.5),
    at(3) - MICROSECOND,
    at(3),
    at(0) + DAY,
]
# Where spans start and end: on minutes, a microsecond either side, inside a minute.
ENDS = [
    at(-1),
    at(0) - MICROSECOND,
    at(0),
    at(0) + MICROSECOND,
    at(0.25),
    at(1) - MICROSECOND,
    at(1),
    at(1) + MICROSECOND,
    at(2.5),
    at(3),
    at(3) + MICROSECOND,
    at(0) + DAY,
    at(5) + DAY,
]
SPANS = list(combinations(ENDS, 2))  # each pair, the earlier first: 78 spans


@pytest.fixture
def stored(rows: Rows) -> Rows:
    rows.logs(
        *(line(time, template_id=1 + n % 2) for n, time in enumerate(TIMES)),
        *(line(time, "shop-payments", "payment declined", template_id=3) for time in TIMES[::2]),
        templates={1: "order placed", 2: "order paid", 3: "payment declined"},
    )
    return rows


def _by_counting_lines(
    since: datetime,
    until: datetime,
    services: Sequence[str] | None,
    template_ids: Sequence[int] | None,
) -> Select[Any, int]:
    """The answer, counted line by line."""
    query = (
        select(log_events.c.template_id, func.count())
        .where(log_events.c.time >= since, log_events.c.time < until)
        .group_by(log_events.c.template_id)
    )
    if services is not None:
        query = query.where(log_events.c.service.in_(services))
    if template_ids is not None:
        query = query.where(log_events.c.template_id.in_(template_ids))
    return query


@pytest.mark.parametrize(
    ("services", "template_ids"),
    [(None, None), (["shop-payments"], None), (None, [1, 3]), (["shop-orders"], [2, 3])],
)
def test_the_counts_are_those_of_the_lines_in_every_span(
    engine: Engine,
    stored: Rows,
    services: Sequence[str] | None,
    template_ids: Sequence[int] | None,
) -> None:
    with engine.connect() as connection:
        for since, until in SPANS:
            counted = lines_by_template(since, until, services=services, template_ids=template_ids)
            got: dict[int, int] = dict(connection.execute(counted).tuples().all())
            by_lines = _by_counting_lines(since, until, services, template_ids)
            expected: dict[int, int] = dict(connection.execute(by_lines).tuples().all())
            assert got == expected, (since, until)


def _plan(engine: Engine, query: ClauseElement) -> str:
    compiled = query.compile(dialect=POSTGRES, compile_kwargs={"render_postcompile": True})
    with engine.connect() as connection:
        connection.exec_driver_sql("SET enable_seqscan = off")  # a few lines: a scan is cheaper
        found = connection.exec_driver_sql(f"EXPLAIN {compiled}", compiled.params).scalars()
        return "\n".join(found)


def test_a_span_of_whole_minutes_reads_only_the_counts(engine: Engine, stored: Rows) -> None:
    plan = _plan(engine, lines_by_template(at(0), at(0) + DAY))
    assert "log_counts" in plan
    assert "log_events" not in plan


def test_an_incidents_error_lines_come_from_the_index_of_error_lines(
    engine: Engine, rows: Rows, platform_db: Database
) -> None:
    # Mostly info lines, as a real span has, with the statistics Postgres plans with.
    rows.logs(
        *(line(at(n / 1_000)) for n in range(2_000)),
        *(line(at(n / 2), severity="error") for n in range(5)),
        templates={1: "order placed"},
    )
    platform_db.execute("ANALYZE log_events")
    with engine.connect() as connection:
        partial = connection.exec_driver_sql(
            "SELECT indexname FROM pg_indexes"
            " WHERE strpos(indexdef, ' WHERE ') > 0 AND strpos(indexdef, 'severity') > 0"
        ).scalars()
        names = set(partial.all())
    query = error_lines(["shop-orders", "shop-payments"], at(0), at(3))
    plan = _plan(engine, query)
    assert names, "no index of error lines"
    assert any(name in plan for name in names), plan
    # As constants, so that a generic plan uses the index too.
    sql = str(query.compile(dialect=POSTGRES, compile_kwargs={"render_postcompile": True}))
    assert "IN ('error', 'fatal')" in sql
