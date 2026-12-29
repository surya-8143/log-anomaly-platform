"""One batch from logs.raw messages to stored, parsed events, with a real database."""

import json
from collections.abc import Iterator
from dataclasses import replace

import pytest
from prometheus_client import REGISTRY

from ingestor_testing import SHOP_PAYMENTS, Database, message, record
from log_ingestor.events import Decoded, LogEvent, decode
from log_ingestor.ingest import Ingestor, ParsedEvent
from log_ingestor.store import Store
from log_ingestor.templates import Templates


@pytest.fixture
def store(database: Database) -> Iterator[Store]:
    store = Store(database.url)
    yield store
    store.close()


def metric(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_a_batch_is_stored_and_passed_on_with_templates(store: Store, database: Database) -> None:
    result = Ingestor(store, Templates()).process([SHOP_PAYMENTS])

    assert result.stored == 4
    assert [p.template for p in result.parsed] == [
        "payment authorized",
        "request completed",
        "payment captured",
        "request completed",
    ]
    ids = [p.template_id for p in result.parsed]
    assert ids[1] == ids[3]
    assert sorted(result.new_templates) == sorted(set(ids))
    events = database.rows("SELECT event_id, template_id FROM log_events")
    assert {(row["event_id"], row["template_id"]) for row in events} == {
        (p.event.event_id, p.template_id) for p in result.parsed
    }
    templates = database.rows("SELECT template_id, template FROM log_templates")
    assert {(row["template_id"], row["template"]) for row in templates} == {
        (p.template_id, p.template) for p in result.parsed
    }
    assert store.load_parser_state() is not None


def test_what_goes_to_logs_parsed() -> None:
    event = LogEvent(
        event_id="a" * 32,
        time_unix_nano=1_797_371_715_293_000_123,
        service="shop-payments",
        severity="info",
        message="payment authorized",
        attributes={"amount_cents": 61048},
        trace_id="1c620e2169496073305d7c8a60694872",
        span_id="4dc5e2cd180897f1",
        stream="stdout",
    )
    parsed = ParsedEvent(event, 3, "payment authorized")

    assert parsed.key == b"shop-payments"
    assert json.loads(parsed.to_json()) == {
        "event_id": "a" * 32,
        # To the microsecond: nanoseconds as a JSON number would not survive JavaScript.
        "time": "2026-12-15T21:55:15.293000Z",
        "service": "shop-payments",
        "severity": "info",
        "message": "payment authorized",
        "template_id": 3,
        "template": "payment authorized",
        "attributes": {"amount_cents": 61048},
        "trace_id": "1c620e2169496073305d7c8a60694872",
        "span_id": "4dc5e2cd180897f1",
        "stream": "stdout",
    }


def test_a_batch_read_again_is_stored_once_and_passed_on_again(store: Store) -> None:
    ingestor = Ingestor(store, Templates())
    first = ingestor.process([SHOP_PAYMENTS])

    again = ingestor.process([SHOP_PAYMENTS])

    assert again.stored == 0
    assert again.new_templates == []
    # logs.parsed gets them again (at least once); readers tell them apart by event_id.
    assert [(p.event.event_id, p.template_id) for p in again.parsed] == [
        (p.event.event_id, p.template_id) for p in first.parsed
    ]


def test_after_a_restart_the_same_lines_get_the_same_template_ids(store: Store) -> None:
    before = Ingestor(store, Templates()).process([SHOP_PAYMENTS])

    restarted = Templates(store.load_parser_state())  # as runner.py starts
    after = Ingestor(store, restarted).process([SHOP_PAYMENTS])

    assert [p.template_id for p in after.parsed] == [p.template_id for p in before.parsed]
    assert after.new_templates == []


def test_the_templates_known_are_counted_across_a_restart(store: Store) -> None:
    """A counter would begin at 0 again, and the day's new ones with it."""
    ingestor = Ingestor(store, Templates())
    assert metric("ingestor_templates") == 0
    ingestor.process([SHOP_PAYMENTS])
    assert metric("ingestor_templates") == 3

    restarted = Ingestor(store, Templates(store.load_parser_state()))
    assert metric("ingestor_templates") == 3  # before its first line
    restarted.process([message("shop-orders", record("order paid"))])
    assert metric("ingestor_templates") == 4


def test_a_message_that_is_not_otlp_json_is_skipped(store: Store) -> None:
    skipped = metric("ingestor_rejected_messages_total")
    good = message("shop-orders", record("order paid"))

    result = Ingestor(store, Templates()).process([b"not json", good])

    assert [p.event.message for p in result.parsed] == ["order paid"]
    assert metric("ingestor_rejected_messages_total") == skipped + 1


def test_unreadable_records_are_counted(store: Store) -> None:
    rejected = metric("ingestor_rejected_records_total")
    no_time = record("x")
    del no_time["timeUnixNano"], no_time["observedTimeUnixNano"]

    result = Ingestor(store, Templates()).process([message("shop-orders", no_time)])

    assert result.parsed == []
    assert metric("ingestor_rejected_records_total") == rejected + 1


def test_records_and_stored_events_are_counted(store: Store) -> None:
    records = metric("ingestor_records_total", service="shop-payments")
    stored = metric("ingestor_events_stored_total")
    ingestor = Ingestor(store, Templates())

    ingestor.process([SHOP_PAYMENTS])
    ingestor.process([SHOP_PAYMENTS])  # read again: records yes, stored no

    assert metric("ingestor_records_total", service="shop-payments") == records + 8
    assert metric("ingestor_events_stored_total") == stored + 4


def test_an_event_that_breaks_the_contract_is_stored_but_not_passed_on(
    store: Store, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # decode() cleans every line (test_contract.py); this one is made by hand to get past it.
    [good] = decode(message("shop-orders", record("order paid"))).events
    bad = replace(good, event_id="b" * 32, severity="")  # the contract wants null, not ""
    monkeypatch.setattr("log_ingestor.ingest.decode", lambda _: Decoded([good, bad], 0))
    violations = metric("ingestor_contract_violations_total")

    result = Ingestor(store, Templates()).process([b"two events"])

    assert [p.event.event_id for p in result.parsed] == [good.event_id]
    assert result.stored == 2
    assert metric("ingestor_contract_violations_total") == violations + 1
    assert database.scalar("SELECT count(*) FROM log_events") == 2


class FailingStore:
    def save_batch(
        self, events: list[tuple[LogEvent, int]], templates: dict[int, str], state: bytes | None
    ) -> int:
        raise ConnectionError("database down")


def test_when_the_database_fails_the_batch_fails() -> None:
    # Nothing is passed on or marked as read; runner.py stops, and the batch is read again.
    with pytest.raises(ConnectionError):
        Ingestor(FailingStore(), Templates()).process([SHOP_PAYMENTS])
