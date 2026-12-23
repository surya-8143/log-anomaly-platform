"""Postgres (platform-db): log events, templates and the parser's state.

`log_events` is split into one partition per UTC day, so old days can be dropped whole
instead of deleted row by row (retention.py, ADR 0028). Partitions are created as days
appear. Only the ingestor, which holds the writer lock, creates or drops them.

`log_counts` holds how many lines each UTC minute has, by service and template (ADR 0077),
so that readers can count a day's lines without reading each one. It is written in the
same transaction as the lines it counts, and a day's minutes are dropped with the day.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime, timedelta
from typing import Any

from psycopg.errors import LockNotAvailable
from sqlalchemy import (
    CheckConstraint,
    Column,
    Connection,
    DateTime,
    Engine,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Table,
    Text,
    create_engine,
    delete,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from log_ingestor.events import LogEvent

# Predictable constraint names, so later migrations can refer to them.
metadata = MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "pk": "pk_%(table_name)s",
    }
)

log_events = Table(
    "log_events",
    metadata,
    Column("time", DateTime(timezone=True), nullable=False),
    Column("event_id", String(32), nullable=False),
    Column("service", String(64), nullable=False),
    Column("severity", String(16)),
    Column("template_id", Integer, nullable=False),
    Column("message", Text, nullable=False),
    Column("attributes", JSONB, nullable=False),
    Column("trace_id", String(32)),
    Column("span_id", String(16)),
    Column("stream", String(8)),
    Column("ingested_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    # A partitioned table's keys must include the partition column. The event ID alone
    # already decides: a line read twice has the same time and the same ID.
    PrimaryKeyConstraint("time", "event_id"),
    Index(None, "service", "time"),
    Index(None, "template_id", "time"),
    Index(None, "trace_id", postgresql_where=text("trace_id IS NOT NULL")),
    # Only the error and fatal lines (ADR 0077): an incident's error lines are found here
    # instead of among all its services' lines. A query uses it only if it names the same
    # severities as constants, not as bound values (the platform API's incidents.py).
    Index(
        "ix_log_events_errors",
        "service",
        "time",
        postgresql_where=text("severity IN ('error', 'fatal')"),
    ),
    postgresql_partition_by="RANGE (time)",
)

# Full-text search over the lines' messages, for the platform API's log search (ADR 0050).
# Postgres' 'simple' words: lower case, no stemming and no stop words, so an order ID or an
# error code matches as written. A search must use the same expression to use the index:
# to_tsvector('simple', message) @@ websearch_to_tsquery('simple', <what was typed>).
# Made on the parent table, it is on every partition, the ones made later too.
SEARCH_CONFIG = "simple"
Index(
    "ix_log_events_message_search",
    func.to_tsvector(text(f"'{SEARCH_CONFIG}'::regconfig"), log_events.c.message),
    postgresql_using="gin",
)

log_templates = Table(
    "log_templates",
    metadata,
    Column("template_id", Integer, primary_key=True, autoincrement=False),
    Column("template", Text, nullable=False),
    Column("first_seen", DateTime(timezone=True), server_default=func.now(), nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)

# How many lines each UTC minute has, by service and template (ADR 0077): the lines
# really stored, so a line read twice counts once. Only the ingestor writes it.
log_counts = Table(
    "log_counts",
    metadata,
    Column("minute", DateTime(timezone=True), nullable=False),
    Column("service", String(64), nullable=False),
    Column("template_id", Integer, nullable=False),
    Column("lines", Integer, nullable=False),
    PrimaryKeyConstraint("minute", "service", "template_id"),
    Index(None, "template_id", "minute"),
)

# Drain3's state (compressed JSON): one row. Only the ingestor writes it.
parser_state = Table(
    "parser_state",
    metadata,
    Column("id", SmallInteger, primary_key=True, autoincrement=False),
    Column("state", LargeBinary, nullable=False),
    Column("saved_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    CheckConstraint("id = 1", name="one_row"),
)

# The number of the Postgres advisory lock that only the running ingestor holds.
WRITER_LOCK = 0x4C4F47  # "LOG"


# The partitions of log_events, with their names and sizes (indexes included).
PARTITIONS = text(
    "SELECT c.relname AS name, pg_total_relation_size(c.oid) AS bytes"
    " FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid"
    " WHERE i.inhparent = 'log_events'::regclass"
)
DAY_PARTITION = re.compile(r"log_events_(\d{8})")


def partition_name(day: date) -> str:
    return f"log_events_{day:%Y%m%d}"


def minute_of(time: datetime) -> datetime:
    """The UTC minute a line's time is in: its row of log_counts."""
    return time.astimezone(UTC).replace(second=0, microsecond=0)


class Store:
    """The ingestor's database: what it needs at start, and one transaction per batch."""

    def __init__(self, database_url: str) -> None:
        self.engine: Engine = create_engine(database_url, pool_size=2, pool_pre_ping=True)
        self._partitions: set[date] = set()

    @contextmanager
    def writer_lock(self, on_wait: Callable[[], None] = lambda: None) -> Iterator[None]:
        """Holds the writer lock for as long as the block runs: two ingestors would each
        learn templates in their own memory and give one message two IDs. If another
        ingestor holds it, calls `on_wait`, then waits for that one to stop."""
        with self.engine.connect() as connection:
            if not connection.scalar(select(func.pg_try_advisory_lock(WRITER_LOCK))):
                on_wait()
                connection.scalar(select(func.pg_advisory_lock(WRITER_LOCK)))
            connection.commit()
            try:
                yield
            finally:
                # If the database went away, so did the lock (it belongs to the session).
                with suppress(SQLAlchemyError):
                    connection.scalar(select(func.pg_advisory_unlock(WRITER_LOCK)))
                    connection.commit()

    def check_counts(self) -> tuple[int, int] | None:
        """Counts every stored line again into log_counts if the counts' total is not the
        number of lines: at the first start after the migration that made log_counts, or
        after an older ingestor (which does not count) stored lines. Returns the lines and
        the total counted before, or None if they agreed.

        The migration cannot count them: in Compose it runs while the older ingestor is
        still writing. Call it with the writer lock held, so that nothing writes lines or
        counts meanwhile."""
        with self.engine.begin() as connection:
            lines = connection.scalar(select(func.count()).select_from(log_events)) or 0
            before = connection.scalar(select(func.sum(log_counts.c.lines))) or 0
            if lines == before:
                return None
            minute = func.date_trunc("minute", log_events.c.time, "UTC")
            key = (minute, log_events.c.service, log_events.c.template_id)
            connection.execute(delete(log_counts))
            connection.execute(
                insert(log_counts).from_select(
                    ["minute", "service", "template_id", "lines"],
                    select(*key, func.count()).group_by(*key),
                )
            )
        return lines, before

    def load_parser_state(self) -> bytes | None:
        with self.engine.connect() as connection:
            state = connection.scalar(select(parser_state.c.state).where(parser_state.c.id == 1))
        return None if state is None else bytes(state)

    def save_batch(
        self,
        events: list[tuple[LogEvent, int]],
        templates: dict[int, str],
        state: bytes | None,
    ) -> int:
        """Stores a batch in one transaction: its events with their template IDs, their
        counts in log_counts, the templates' current texts, and the parser's state if it
        changed. Events already stored (a batch read again) are skipped, and not counted.
        Returns how many events were new."""
        new_days = {event.time.date() for event, _ in events} - self._partitions
        with self.engine.begin() as connection:
            _create_partitions(connection, new_days)
            stored: Counter[tuple[datetime, str, int]] = Counter()
            for chunk in _chunks(events, 1_000):  # Postgres takes at most 65,535 values
                rows = [_row(event, template_id) for event, template_id in chunk]
                statement = (
                    insert(log_events)
                    .values(rows)
                    .on_conflict_do_nothing(index_elements=["time", "event_id"])
                    .returning(log_events.c.time, log_events.c.service, log_events.c.template_id)
                )
                for time, service, template_id in connection.execute(statement):
                    stored[minute_of(time), service, template_id] += 1
            _count(connection, stored)
            if templates:
                upsert = insert(log_templates).values(
                    [{"template_id": tid, "template": text} for tid, text in templates.items()]
                )
                connection.execute(
                    upsert.on_conflict_do_update(
                        index_elements=["template_id"],
                        set_={"template": upsert.excluded.template, "updated_at": func.now()},
                        where=log_templates.c.template.is_distinct_from(upsert.excluded.template),
                    )
                )
            if state is not None:
                upsert = insert(parser_state).values(id=1, state=state)
                connection.execute(
                    upsert.on_conflict_do_update(
                        index_elements=["id"],
                        set_={"state": upsert.excluded.state, "saved_at": func.now()},
                    )
                )
        # Only now that the transaction committed do the new partitions surely exist.
        self._partitions |= new_days
        return stored.total()

    def days(self) -> dict[date, int]:
        """The days stored, oldest first, each with its size in bytes (indexes included).
        A partition made by hand, with a name the ingestor does not give, is left out."""
        with self.engine.connect() as connection:
            rows = connection.execute(PARTITIONS).all()
        days = {}
        for name, size in rows:
            match = DAY_PARTITION.fullmatch(name)
            if match:
                days[date.fromisoformat(match[1])] = size  # 20261216 is ISO 8601 too
        return dict(sorted(days.items()))

    def drop_day(self, day: date, lock_timeout_s: float = 2.0) -> bool:
        """Drops a day's partition, with its rows and indexes, and its minutes' counts.
        Returns False, leaving both, if readers kept log_events busy for longer than
        `lock_timeout_s`.

        Dropping a partition needs log_events to itself for a moment. Without a timeout, a
        long query would make the drop wait, and every query after it would wait too."""
        try:
            with self.engine.begin() as connection:
                connection.execute(
                    select(func.set_config("lock_timeout", f"{lock_timeout_s * 1000:.0f}ms", True))
                )
                # DDL takes no bound parameters; the name is made from a date.
                connection.execute(text(f"DROP TABLE IF EXISTS {partition_name(day)}"))
                start = datetime(day.year, day.month, day.day, tzinfo=UTC)
                connection.execute(
                    delete(log_counts).where(
                        log_counts.c.minute >= start,
                        log_counts.c.minute < start + timedelta(days=1),
                    )
                )
        except OperationalError as exc:
            if isinstance(exc.orig, LockNotAvailable):
                return False
            raise
        self._partitions.discard(day)  # a line for that day arriving late makes it again
        return True

    def close(self) -> None:
        self.engine.dispose()


def _create_partitions(connection: Connection, days: set[date]) -> None:
    for day in sorted(days):
        start = datetime(day.year, day.month, day.day, tzinfo=UTC)
        end = start + timedelta(days=1)
        # DDL takes no bound parameters; the values are dates formatted here.
        connection.execute(
            text(
                f"CREATE TABLE IF NOT EXISTS {partition_name(day)} PARTITION OF log_events "
                f"FOR VALUES FROM ('{start.isoformat()}') TO ('{end.isoformat()}')"
            )
        )


def _count(connection: Connection, stored: Counter[tuple[datetime, str, int]]) -> None:
    """Adds the stored lines to their minutes' counts, in the order of the key."""
    for chunk in _chunks(sorted(stored.items()), 1_000):
        upsert = insert(log_counts).values(
            [
                {"minute": minute, "service": service, "template_id": template_id, "lines": n}
                for (minute, service, template_id), n in chunk
            ]
        )
        connection.execute(
            upsert.on_conflict_do_update(
                index_elements=["minute", "service", "template_id"],
                set_={"lines": log_counts.c.lines + upsert.excluded.lines},
            )
        )


def _row(event: LogEvent, template_id: int) -> dict[str, Any]:
    return {
        "time": event.time,
        "event_id": event.event_id,
        "service": event.service,
        "severity": event.severity,
        "template_id": template_id,
        "message": event.message,
        "attributes": event.attributes,
        "trace_id": event.trace_id,
        "span_id": event.span_id,
        "stream": event.stream,
    }


def _chunks[T](items: list[T], size: int) -> Iterable[list[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]
