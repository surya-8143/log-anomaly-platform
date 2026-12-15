"""The database part: one transaction per batch, a partition per day, nothing twice."""

import threading
from collections.abc import Iterator
from dataclasses import replace

import pytest
from sqlalchemy.exc import DataError, IntegrityError

from ingestor_testing import DAY_NS, SHOP_PAYMENTS, T0, Database, message, record
from log_ingestor.events import LogEvent, decode
from log_ingestor.store import Store


@pytest.fixture
def store(database: Database) -> Iterator[Store]:
    store = Store(database.url)
    yield store
    store.close()


def events(*records: dict[str, object]) -> list[LogEvent]:
    return decode(message("shop-orders", *records)).events


def test_a_batch_is_stored_with_its_templates_and_state(store: Store, database: Database) -> None:
    batch = [(event, 7) for event in decode(SHOP_PAYMENTS).events]

    stored = store.save_batch(batch, {7: "payment <*>"}, b"state-1")

    assert stored == 4
    row = database.rows("SELECT * FROM log_events WHERE message = 'payment authorized'")[0]
    assert row["service"] == "shop-payments"
    assert row["template_id"] == 7
    assert row["attributes"]["amount_cents"] == 61048
    assert row["trace_id"] == "1c620e2169496073305d7c8a60694872"
    assert row["stream"] == "stdout"
    assert database.rows("SELECT template_id, template FROM log_templates") == [
        {"template_id": 7, "template": "payment <*>"}
    ]
    assert store.load_parser_state() == b"state-1"


def test_a_batch_read_again_stores_nothing_twice(store: Store, database: Database) -> None:
    batch = [(event, 1) for event in decode(SHOP_PAYMENTS).events]
    store.save_batch(batch, {1: "x"}, None)

    assert store.save_batch(batch, {1: "x"}, None) == 0
    # Half old, half new: only the new half counts.
    more = [(event, 1) for event in events(record("order paid", time_ns=T0))]
    assert store.save_batch(batch[:2] + more, {1: "x"}, None) == 1
    assert database.scalar("SELECT count(*) FROM log_events") == 5


def test_each_day_gets_its_own_partition(store: Store, database: Database) -> None:
    batch = [
        (event, 1)
        for event in events(
            record("a", time_ns=T0),
            record("b", time_ns=T0 + DAY_NS),
            record("c", time_ns=T0 + DAY_NS + 1_000_000),
        )
    ]

    store.save_batch(batch, {1: "x"}, None)

    assert database.partitions() == ["log_events_20261216", "log_events_20261217"]
    assert database.rows(
        "SELECT tableoid::regclass::text AS part, count(*) AS n FROM log_events"
        " GROUP BY 1 ORDER BY 1"
    ) == [{"part": "log_events_20261216", "n": 1}, {"part": "log_events_20261217", "n": 2}]


def test_a_restart_makes_a_partition_dropped_meanwhile_again(
    store: Store, database: Database
) -> None:
    store.save_batch([(event, 1) for event in events(record("a"))], {1: "x"}, None)
    database.reset()  # the day dropped while the ingestor runs (task 4.5 drops old days)

    # The store remembers the days it made, so the batch fails: the ingestor stops...
    with pytest.raises(IntegrityError, match="no partition"):
        store.save_batch([(event, 1) for event in events(record("b"))], {1: "x"}, None)
    # ...and, started again, makes the day again.
    again = Store(database.url)
    try:
        assert again.save_batch([(event, 1) for event in events(record("b"))], {1: "x"}, None)
    finally:
        again.close()


def test_a_failed_batch_leaves_nothing_behind(store: Store, database: Database) -> None:
    good = events(record("a"))[0]
    too_long = replace(good, event_id="x" * 40)  # does not fit its column

    with pytest.raises(DataError, match="too long"):
        store.save_batch([(good, 1), (too_long, 1)], {1: "x"}, b"state")

    assert database.scalar("SELECT count(*) FROM log_events") == 0
    assert database.scalar("SELECT count(*) FROM log_templates") == 0
    assert store.load_parser_state() is None
    # The day's partition was rolled back with the rest, and is made again next time.
    assert store.save_batch([(good, 1)], {1: "x"}, None) == 1


def test_a_template_text_is_updated_when_it_changes(store: Store, database: Database) -> None:
    batch = [(event, 3) for event in events(record("a"))]
    store.save_batch(batch, {3: "cache refresh for north"}, None)
    first = database.rows("SELECT * FROM log_templates")[0]

    store.save_batch(batch, {3: "cache refresh for north"}, None)  # same text
    assert database.rows("SELECT * FROM log_templates")[0] == first

    store.save_batch(batch, {3: "cache refresh for <*>"}, None)
    changed = database.rows("SELECT * FROM log_templates")[0]
    assert changed["template"] == "cache refresh for <*>"
    assert changed["first_seen"] == first["first_seen"]
    assert changed["updated_at"] > first["updated_at"]


def test_the_parser_state_is_replaced_and_kept_when_unchanged(store: Store) -> None:
    batch = [(event, 1) for event in events(record("a"))]
    assert store.load_parser_state() is None

    store.save_batch(batch, {1: "a"}, b"one")
    store.save_batch(batch, {1: "a"}, b"two")
    store.save_batch(batch, {1: "a"}, None)

    assert store.load_parser_state() == b"two"


def test_a_big_batch_is_stored_in_chunks(store: Store, database: Database) -> None:
    batch = [(event, 1) for event in events(*(record(f"n {i}", i=i) for i in range(2_500)))]

    assert store.save_batch(batch, {1: "n <NUM>"}, None) == 2_500
    assert database.scalar("SELECT count(*) FROM log_events") == 2_500


def test_a_second_ingestor_waits_for_the_first(database: Database) -> None:
    first, second = Store(database.url), Store(database.url)
    waited = threading.Event()
    got_it = threading.Event()

    def start_second() -> None:
        with second.writer_lock(on_wait=waited.set):
            got_it.set()

    try:
        with first.writer_lock():
            thread = threading.Thread(target=start_second)
            thread.start()
            assert waited.wait(5)
            assert not got_it.wait(0.3)  # still waiting
        assert got_it.wait(5)  # the first stopped: the second goes on
        thread.join(5)
    finally:
        first.close()
        second.close()
