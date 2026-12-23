"""Retention: days whose lines are all older than N days are dropped whole; the last N days
always stay. The database is a real Postgres (Testcontainers)."""

import io
import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from prometheus_client import REGISTRY
from sqlalchemy import create_engine, text

from ingestor_testing import DAY_NS, T0, Database, message, record
from log_ingestor.config import SERVICE
from log_ingestor.events import decode
from log_ingestor.retention import drop_old_days, expired
from log_ingestor.store import Store
from py_common.logs import configure_logging

# T0 is 2026-12-16 09:00 UTC; "now" is that afternoon.
NOW = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
DEC_1, DEC_8, DEC_9, DEC_16 = (T0 - days * DAY_NS for days in (15, 8, 7, 0))


def metric(name: str) -> float:
    return REGISTRY.get_sample_value(name) or 0.0


def save(store: Store, *records: dict[str, Any]) -> int:
    events = decode(message("shop-orders", *records)).events
    return store.save_batch([(event, 1) for event in events], {1: "x"}, None)


@pytest.fixture
def logs() -> Iterator[Callable[[], list[dict[str, Any]]]]:
    """The log lines written during the test."""
    stream = io.StringIO()
    configure_logging(SERVICE, stream=stream)
    yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    configure_logging(SERVICE)


@pytest.mark.parametrize(
    ("keep_from", "gone"),
    [
        ("2026-12-09T13:00:00+00:00", True),
        ("2026-12-09T00:00:00+00:00", True),  # the day ended exactly then
        ("2026-12-08T23:59:59.999999+00:00", False),  # its last moment is not old enough
    ],
)
def test_a_day_goes_once_all_of_it_is_older_than_the_retention(keep_from: str, gone: bool) -> None:
    assert expired(date(2026, 12, 8), datetime.fromisoformat(keep_from)) is gone


@given(
    now=st.datetimes(datetime(2000, 1, 1), datetime(2100, 1, 1), timezones=st.just(UTC)),
    keep_days=st.integers(1, 60),
)
def test_the_last_n_days_are_always_kept(now: datetime, keep_days: int) -> None:
    keep_from = now - timedelta(days=keep_days)
    history = [now.date() - timedelta(days=n) for n in range(keep_days + 30)]

    kept = [day for day in history if not expired(day, keep_from)]

    # From the day where "N days ago" falls up to today: N + 1 days, two of them partly.
    assert min(kept) == keep_from.date()
    assert len(kept) == keep_days + 1


def test_days_older_than_the_retention_are_dropped_whole(
    store: Store, database: Database, logs: Callable[[], list[dict[str, Any]]]
) -> None:
    save(
        store,
        *(record(f"line {n}", time_ns=t) for n, t in enumerate([DEC_1, DEC_8, DEC_9, DEC_16])),
    )
    sizes = store.days()
    dropped_before = metric("ingestor_days_dropped_total")

    dropped = drop_old_days(store, 7, NOW)

    assert dropped == [date(2026, 12, 1), date(2026, 12, 8)]
    # 9 December stays: its line is more than 7 days old, but the end of that day is not.
    assert database.partitions() == ["log_events_20261209", "log_events_20261216"]
    assert database.scalar("SELECT count(*) FROM log_events") == 2
    assert database.counts() == database.lines_by_minute()  # the days' counts went too
    assert metric("ingestor_days_dropped_total") == dropped_before + 2
    assert metric("ingestor_stored_days") == 2
    assert metric("ingestor_stored_bytes") == sizes[date(2026, 12, 9)] + sizes[date(2026, 12, 16)]
    [line] = logs()
    assert line["msg"] == "old days dropped"
    assert line["level"] == "info"
    assert line["days"] == ["2026-12-01", "2026-12-08"]
    assert line["freed_bytes"] == sizes[date(2026, 12, 1)] + sizes[date(2026, 12, 8)]
    # Run again: nothing more to drop, and nothing logged.
    assert drop_old_days(store, 7, NOW) == []
    assert len(logs()) == 1


def test_the_stored_days_are_listed_oldest_first_with_their_size(store: Store) -> None:
    save(store, record("b", time_ns=DEC_16), record("a", time_ns=DEC_8))

    days = store.days()

    assert list(days) == [date(2026, 12, 8), date(2026, 12, 16)]
    assert all(size > 0 for size in days.values())


def test_a_line_arriving_late_for_a_dropped_day_is_stored_again(
    store: Store, database: Database
) -> None:
    save(store, record("old", time_ns=DEC_8))
    drop_old_days(store, 7, NOW)

    # The store knows the day is gone and makes it again (rare: logs.raw keeps one day)...
    assert save(store, record("late", time_ns=DEC_8 + 1_000)) == 1
    assert database.partitions() == ["log_events_20261208"]
    assert database.counts() == database.lines_by_minute()  # the late line, once
    # ...and the next run drops it again.
    assert drop_old_days(store, 7, NOW) == [date(2026, 12, 8)]


def test_a_partition_made_by_hand_is_left_alone(store: Store, database: Database) -> None:
    database.execute(
        "CREATE TABLE log_events_2020 PARTITION OF log_events"
        " FOR VALUES FROM ('2020-01-01') TO ('2021-01-01')"
    )

    assert store.days() == {}
    assert drop_old_days(store, 7, NOW) == []
    assert database.partitions() == ["log_events_2020"]


def test_a_day_that_a_reader_keeps_busy_is_left_for_the_next_run(
    store: Store, database: Database
) -> None:
    save(store, record("old", time_ns=DEC_8))
    reader = create_engine(database.url)
    try:
        with reader.connect() as connection:
            # Without the lock timeout, the drop would wait for this reader for ever: the
            # server ends the reader after 5 s, and the test fails instead of hanging.
            connection.execute(text("SET idle_in_transaction_session_timeout = '5s'"))
            # A query still running: its transaction holds log_events open.
            connection.execute(text("SELECT count(*) FROM log_events"))

            assert store.drop_day(date(2026, 12, 8), lock_timeout_s=0.1) is False
            assert database.partitions() == ["log_events_20261208"]
            assert database.counts() == database.lines_by_minute()  # kept with the day
        # The reader is done.
        assert store.drop_day(date(2026, 12, 8), lock_timeout_s=0.1) is True
    finally:
        reader.dispose()
    assert database.partitions() == []


class BusyStore:
    """Every drop finds the tables busy."""

    def __init__(self, days: dict[date, int]) -> None:
        self._days = days

    def days(self) -> dict[date, int]:
        return dict(self._days)

    def drop_day(self, day: date) -> bool:
        return False


def test_a_busy_day_is_logged_and_still_counted_as_stored(
    logs: Callable[[], list[dict[str, Any]]],
) -> None:
    store = BusyStore({date(2026, 12, 1): 100, date(2026, 12, 16): 50})

    assert drop_old_days(store, 7, NOW) == []

    [line] = logs()
    assert line["msg"] == "old days not dropped yet"
    assert line["level"] == "warn"
    assert line["days"] == ["2026-12-01"]
    assert metric("ingestor_stored_days") == 2
    assert metric("ingestor_stored_bytes") == 150
