"""The publisher (live.py, ADR 0055): the live outbox's events to events.live, oldest
first, each keeping the contract and carrying its incident as it is now, marked only once
the topic has confirmed them; nothing marked when it has not."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

import pytest
from confluent_kafka import KafkaError, Message

from contracts_testing import errors
from correlator import live
from correlator.correlate import Correlator
from correlator.discord import Notice
from correlator.live import Delivered, Publisher, PublishError, message
from correlator_testing import MINUTE, NOW, ORDERS, PAYMENTS, T0, window
from py_common.contracts import IncidentEvent

TOPIC = "events.live"


def notices(*steps: Callable[[Correlator], None]) -> list[Notice]:
    """The events the core makes of the steps, numbered from 1, each with its incident as
    it is at the end."""
    core = Correlator(clock=lambda: NOW)
    for step in steps:
        step(core)
    changes = core.take()
    return [
        Notice(number, event, changes.incidents[event.incident_id])
        for number, event in enumerate(changes.events, start=1)
    ]


def opened_then_escalated() -> list[Notice]:
    return notices(
        lambda core: core.add(window(ORDERS, minute=1, errors=3)),
        lambda core: core.add(window(PAYMENTS, minute=2, lines=0)),  # silent: critical
    )


@dataclass
class Outbox:
    notices: list[Notice]
    marked: list[tuple[list[int], datetime]] = field(default_factory=list)
    reads: int = 0

    def unpublished(self, limit: int) -> list[Notice]:
        self.reads += 1
        done = {event_id for ids, _ in self.marked for event_id in ids}
        return [notice for notice in self.notices if notice.event_id not in done][:limit]

    def mark_published(self, event_ids: Sequence[int], at: datetime) -> None:
        self.marked.append((list(event_ids), at))


@dataclass
class Producer:
    """Confirms what was produced at flush: with `error` if set; `unconfirmed` is what
    flush says is still waiting. `full` BufferErrors come first."""

    error: KafkaError | None = None
    unconfirmed: int = 0
    full: int = 0
    sent: list[tuple[str, bytes, bytes]] = field(default_factory=list)
    flushes: int = 0
    polls: int = 0
    _waiting: list[Delivered] = field(default_factory=list)

    def produce(self, topic: str, *, value: bytes, key: bytes, on_delivery: Delivered) -> None:
        if self.full:
            self.full -= 1
            raise BufferError("Local: Queue full")
        self.sent.append((topic, key, value))
        self._waiting.append(on_delivery)

    def poll(self, timeout: float) -> int:
        self.polls += 1
        return 0

    def flush(self, timeout: float) -> int:
        self.flushes += 1
        for delivered in self._waiting:
            delivered(self.error, cast(Message, None))
        self._waiting.clear()
        return self.unconfirmed

    def values(self) -> list[dict[str, Any]]:
        return [json.loads(value) for _, _, value in self.sent]


def publisher(outbox: Outbox, producer: Producer) -> Publisher:
    return Publisher(outbox, producer, TOPIC, clock=lambda: NOW + MINUTE)


def test_it_sends_the_outbox_in_order_and_marks_it_once_confirmed() -> None:
    outbox, producer = Outbox(opened_then_escalated()), Producer()

    publisher(outbox, producer)()  # at start: whatever a crash left

    [opened, escalated] = producer.values()
    assert [(topic, key) for topic, key, _ in producer.sent] == [
        (TOPIC, outbox.notices[0].incident.incident_id.encode())
    ] * 2
    assert errors(TOPIC, opened) == []
    assert errors(TOPIC, escalated) == []
    assert (opened["event_id"], opened["kind"], opened["severity"]) == (1, "opened", "major")
    assert (escalated["event_id"], escalated["kind"], escalated["severity"]) == (
        2,
        "escalated",
        "critical",
    )
    assert opened["incident"] == escalated["incident"]  # as it is now: critical already
    assert opened["incident"]["silent_services"] == [PAYMENTS]
    assert outbox.marked == [([1, 2], NOW + MINUTE)]
    assert producer.flushes == 1


def test_it_reads_the_outbox_again_only_once_woken() -> None:
    outbox = Outbox(opened_then_escalated())
    send = publisher(outbox, Producer())

    send()
    send()
    assert outbox.reads == 1

    send.wake()
    send()
    assert outbox.reads == 2


@pytest.mark.parametrize(
    "producer",
    [Producer(error=KafkaError(KafkaError._MSG_TIMED_OUT)), Producer(unconfirmed=1)],
    ids=["refused", "not-confirmed"],
)
def test_an_event_not_confirmed_stops_it_and_stays_in_the_outbox(producer: Producer) -> None:
    outbox = Outbox(opened_then_escalated())

    with pytest.raises(PublishError, match=f"incident events .* {TOPIC}"):
        publisher(outbox, producer)()

    assert outbox.marked == []  # sent again after the restart


def test_a_full_queue_is_waited_out() -> None:
    outbox, producer = Outbox(opened_then_escalated()), Producer(full=2)

    publisher(outbox, producer)()

    assert producer.polls == 2
    assert len(producer.sent) == 2
    assert outbox.marked == [([1, 2], NOW + MINUTE)]


def test_a_long_outbox_goes_a_chunk_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "CHUNK", 2)
    many = [
        Notice(number, notice.event, notice.incident)
        for number, notice in enumerate(opened_then_escalated() * 3, start=1)
    ][:5]
    outbox, producer = Outbox(many), Producer()

    publisher(outbox, producer)()

    assert [ids for ids, _ in outbox.marked] == [[1, 2], [3, 4], [5]]
    assert producer.flushes == 3  # each chunk confirmed before it is marked


def test_a_resolved_incident_says_when() -> None:
    [*_, resolved] = notices(
        lambda core: core.add(window(ORDERS, minute=1)),
        lambda core: core.progress(T0 + 6 * MINUTE),  # 3 minutes judged past its end
    )

    sent = message(resolved)

    assert (sent.kind, sent.incident.status, sent.incident.resolved_at) == (
        "resolved",
        "resolved",
        NOW,
    )
    as_json = sent.model_dump_json()
    assert '"resolved_at":"2026-12-21T10:30:00Z"' in as_json
    assert IncidentEvent.model_validate_json(as_json, strict=True) == sent
