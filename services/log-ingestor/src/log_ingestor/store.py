"""Postgres (platform-db): log events, templates and the parser's state.

`log_events` is split into one partition per UTC day, so old days can be dropped whole
instead of deleted row by row (retention.py, ADR 0028). Partitions are created as days
appear. Only the ingestor, which holds the writer lock, creates or drops them.
"""

import re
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
        """Stores a batch in one transaction: its events with their template IDs, the
        templates' current texts, and the parser's state if it changed. Events already
        stored (a batch read again) are skipped. Returns how many events were new."""
        new_days = {event.time.date() for event, _ in events} - self._partitions
        with self.engine.begin() as connection:
            _create_partitions(connection, new_days)
            stored = 0
            for chunk in _chunks(events, 1_000):  # Postgres takes at most 65,535 values
                rows = [_row(event, template_id) for event, template_id in chunk]
                statement = (
                    insert(log_events)
                    .values(rows)
                    .on_conflict_do_nothing(index_elements=["time", "event_id"])
                    .returning(log_events.c.event_id)
                )
                stored += len(connection.execute(statement).all())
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
        return stored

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
        """Drops a day's partition, with its rows and indexes. Returns False, leaving it,
        if readers kept log_events busy for longer than `lock_timeout_s`.

        Dropping a partition needs log_events to itself for a moment. Without a timeout, a
        long query would make the drop wait, and every query after it would wait too."""
        try:
            with self.engine.begin() as connection:
                connection.execute(
                    select(func.set_config("lock_timeout", f"{lock_timeout_s * 1000:.0f}ms", True))
                )
                # DDL takes no bound parameters; the name is made from a date.
                connection.execute(text(f"DROP TABLE IF EXISTS {partition_name(day)}"))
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
