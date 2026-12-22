"""Incident events to the topic events.live (ADR 0055), from which the API sends them on
to the dashboards over its WebSocket.

A chore of the correlator's loop, like the notifier: it is woken when a batch has stored
events, and at start, for the events a crash left unsent. Then one call sends every
event in the live outbox, oldest first, a chunk at a time, and marks a chunk as sent
once the topic has confirmed all of it.

- **In order:** an incident's events share a key, so a partition, and the producer is
  idempotent, so its retries never repeat or reorder a message. The topic has one
  partition (deploy/redpanda/create-topics.sh), so all events keep their order.
- **At least once:** a crash between the topic's confirmation and the mark sends the
  events again at the next start; readers drop repeats by `event_id`.
- **The incident as it is now** goes with each event (contracts/events.live.schema.json),
  so a dashboard needs no second request to show it.
- **Crash-only,** as for the anomalies topic: an event the topic refuses, or does not
  confirm within `FLUSH_TIMEOUT_S`, stops the correlator (PublishError). The topic is on
  the Redpanda the correlator reads from, so the correlator could not go on without it
  anyway. The events wait in the outbox and are sent after the restart.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Protocol

from confluent_kafka import KafkaError, Message

from correlator import metrics
from correlator.correlate import Clock, wall_clock
from correlator.discord import Notice
from py_common.contracts import IncidentEvent
from py_common.contracts.events_live import IncidentState

CHUNK = 500  # events per round: read, sent, confirmed, marked
FLUSH_TIMEOUT_S = 30.0  # how long the topic may take to confirm a chunk

Delivered = Callable[[KafkaError | None, Message], None]


class PublishError(RuntimeError):
    """events.live did not confirm every event sent."""


class Outbox(Protocol):
    """The part of the store the publisher uses (store.py)."""

    def unpublished(self, limit: int) -> list[Notice]: ...
    def mark_published(self, event_ids: Sequence[int], at: datetime) -> None: ...


class Writer(Protocol):
    """The part of a Kafka producer the publisher uses."""

    def produce(self, topic: str, *, value: bytes, key: bytes, on_delivery: Delivered) -> None: ...
    def poll(self, timeout: float) -> int: ...
    def flush(self, timeout: float) -> int: ...


def message(notice: Notice) -> IncidentEvent:
    """The event as events.live carries it."""
    event, incident = notice.event, notice.incident
    return IncidentEvent(
        event_id=notice.event_id,
        kind=event.kind,
        severity=event.severity,
        at=event.at,
        incident=IncidentState(
            incident_id=incident.incident_id,
            status=incident.status,
            severity=incident.severity,
            started_at=incident.started,
            last_end_at=incident.last_end,
            detected_at=incident.detected_at,
            opened_at=incident.opened_at,
            resolved_at=incident.resolved_at,
            services=incident.services,
            silent_services=incident.silent_services,
            error_services=incident.error_services,
            windows=incident.windows,
            traces=incident.traces,
        ),
    )


class Publisher:
    """Sends the live outbox's events to events.live when woken."""

    def __init__(
        self, outbox: Outbox, producer: Writer, topic: str, clock: Clock = wall_clock
    ) -> None:
        self._outbox = outbox
        self._producer = producer
        self._topic = topic
        self._clock = clock
        self._pending = True  # look for events a previous run left unsent

    def wake(self) -> None:
        """New events are in the outbox."""
        self._pending = True

    def __call__(self) -> None:
        if not self._pending:
            return
        while chunk := self._outbox.unpublished(CHUNK):
            self._send(chunk)
            self._outbox.mark_published([notice.event_id for notice in chunk], self._clock())
            metrics.LIVE_EVENTS.inc(len(chunk))
            if len(chunk) < CHUNK:
                break
        self._pending = False

    def _send(self, chunk: Sequence[Notice]) -> None:
        failures: list[KafkaError] = []

        def delivered(error: KafkaError | None, _: Message) -> None:
            if error is not None:
                failures.append(error)

        for notice in chunk:
            value = message(notice).model_dump_json().encode()
            key = notice.incident.incident_id.encode()
            while True:
                try:
                    self._producer.produce(self._topic, value=value, key=key, on_delivery=delivered)
                    break
                except BufferError:  # the producer's local queue is full: let it send some
                    self._producer.poll(1.0)
        waiting = self._producer.flush(FLUSH_TIMEOUT_S)
        if failures:
            raise PublishError(
                f"{len(failures)} incident events refused by {self._topic},"
                f" the first with: {failures[0]}"
            )
        if waiting:
            raise PublishError(
                f"{waiting} incident events not confirmed by {self._topic}"
                f" within {FLUSH_TIMEOUT_S:.0f} s"
            )
