"""The Kafka loop's order: store, pass on, wait for logs.parsed to confirm, then mark the
batch as read; and stop on any failure before marking it. Kafka here is a fake;
test_pipeline.py runs the whole ingestor against a real Redpanda."""

import json
import threading
from collections import deque
from collections.abc import Callable
from typing import Literal

import pytest
from confluent_kafka import KafkaError, KafkaException, Message, TopicPartition

from ingestor_testing import SHOP_PAYMENTS, message, record
from log_ingestor.config import Settings
from log_ingestor.events import LogEvent
from log_ingestor.ingest import Ingestor
from log_ingestor.runner import Every, PublishError, loop
from log_ingestor.templates import Templates

Delivered = Callable[[KafkaError | None, Message], None]


class MemoryStore:
    def __init__(self, timeline: list[str]) -> None:
        self.events: dict[str, LogEvent] = {}
        self._timeline = timeline

    def save_batch(
        self, events: list[tuple[LogEvent, int]], templates: dict[int, str], state: bytes | None
    ) -> int:
        new = [event for event, _ in events if event.event_id not in self.events]
        self.events.update((event.event_id, event) for event in new)
        self._timeline.append("store")
        return len(new)


class FakeConsumer:
    """Hands out the given batches, then sets `stop`, as a SIGTERM would."""

    def __init__(
        self, batches: list[list[Message]], stop: threading.Event, timeline: list[str]
    ) -> None:
        self._batches = deque(batches)
        self._stop = stop
        self._timeline = timeline

    def consume(self, num_messages: int, timeout: float) -> list[Message]:
        if not self._batches:
            self._stop.set()
            return []
        return self._batches.popleft()

    def commit(self, *, asynchronous: Literal[False]) -> list[TopicPartition]:
        self._timeline.append("commit")
        return []


class FakeProducer:
    def __init__(
        self, timeline: list[str], error: KafkaError | None = None, unconfirmed: int = 0
    ) -> None:
        self.sent: list[tuple[str, bytes, bytes]] = []
        self.full_once = False  # the first produce finds the local queue full
        self._waiting: list[Delivered] = []
        self._timeline = timeline
        self._error = error
        self._unconfirmed = unconfirmed

    def produce(self, topic: str, *, value: bytes, key: bytes, on_delivery: Delivered) -> None:
        if self.full_once:
            self.full_once = False
            raise BufferError("Local: Queue full")
        self.sent.append((topic, key, value))
        self._waiting.append(on_delivery)
        self._timeline.append("produce")

    def poll(self, timeout: float) -> int:
        self._timeline.append("poll")
        return 0

    def flush(self, timeout: float) -> int:
        self._timeline.append("flush")
        for delivered in self._waiting:
            delivered(self._error, Message(topic="logs.parsed"))
        self._waiting.clear()
        return self._unconfirmed


class Run:
    """The loop with fakes that all write to one timeline."""

    def __init__(
        self, *batches: list[Message], error: KafkaError | None = None, unconfirmed: int = 0
    ) -> None:
        self.timeline: list[str] = []
        self.stop = threading.Event()
        self.store = MemoryStore(self.timeline)
        self.consumer = FakeConsumer(list(batches), self.stop, self.timeline)
        self.producer = FakeProducer(self.timeline, error, unconfirmed)

    def __call__(self) -> None:
        settings = Settings(parsed_topic="logs.parsed", batch_wait_ms=1)
        ingestor = Ingestor(self.store, Templates())
        chores = [lambda: self.timeline.append("chores")]
        loop(settings, ingestor, self.consumer, self.producer, self.stop, chores)


def kafka(*payloads: bytes) -> list[Message]:
    return [Message(topic="logs.raw", value=payload) for payload in payloads]


def test_a_batch_is_marked_as_read_only_after_logs_parsed_confirmed_it() -> None:
    run = Run(kafka(SHOP_PAYMENTS))

    run()

    # The chores run after the commit, never inside a batch; also after the empty poll.
    assert run.timeline == ["store", *["produce"] * 4, "flush", "commit", "chores", "chores"]
    topics = {topic for topic, _, _ in run.producer.sent}
    assert topics == {"logs.parsed"}
    assert {key for _, key, _ in run.producer.sent} == {b"shop-payments"}
    sent = [json.loads(value)["event_id"] for _, _, value in run.producer.sent]
    assert sent == list(run.store.events)


def test_batch_after_batch_until_stopped() -> None:
    orders = message("shop-orders", record("order paid"))
    run = Run(kafka(SHOP_PAYMENTS), [], kafka(orders))

    run()

    assert run.timeline.count("commit") == 2  # the empty poll marks nothing
    assert len(run.store.events) == 5
    assert run.stop.is_set()
    assert run.timeline.count("chores") == 4  # after each poll


def test_a_delivery_error_stops_before_marking_the_batch_as_read() -> None:
    run = Run(kafka(SHOP_PAYMENTS), error=KafkaError(KafkaError._MSG_TIMED_OUT))

    with pytest.raises(PublishError, match=r"4 events refused by logs\.parsed.*_MSG_TIMED_OUT"):
        run()

    assert run.timeline[-1] == "flush"  # no commit


def test_events_not_confirmed_in_time_stop_before_marking_the_batch_as_read() -> None:
    run = Run(kafka(SHOP_PAYMENTS), unconfirmed=2)

    with pytest.raises(PublishError, match=r"2 events not confirmed by logs\.parsed"):
        run()

    assert run.timeline[-1] == "flush"  # no commit


def test_a_full_local_queue_waits_and_sends_again() -> None:
    run = Run(kafka(SHOP_PAYMENTS))
    run.producer.full_once = True

    run()

    assert run.timeline[:3] == ["store", "poll", "produce"]
    assert len(run.producer.sent) == 4


def test_a_batch_of_unreadable_messages_is_still_marked_as_read() -> None:
    # Otherwise one bad message would be read again forever.
    run = Run(kafka(b"not json"))

    run()

    assert run.timeline == ["store", "flush", "commit", "chores", "chores"]
    assert run.producer.sent == []


def test_a_passing_kafka_error_is_skipped() -> None:
    eof = Message(error=KafkaError(KafkaError._PARTITION_EOF))
    run = Run([eof, *kafka(SHOP_PAYMENTS)])

    run()

    assert len(run.store.events) == 4
    assert "commit" in run.timeline


def test_a_fatal_kafka_error_stops_the_loop() -> None:
    fatal = Message(error=KafkaError(KafkaError._FATAL, "fenced", fatal=True))
    run = Run([fatal, *kafka(SHOP_PAYMENTS)])

    with pytest.raises(KafkaException, match="fenced"):
        run()

    assert run.timeline == []


def test_a_chore_runs_at_once_then_when_it_is_due_again() -> None:
    clock = [100.0]
    runs: list[float] = []
    chore = Every(60.0, lambda: runs.append(clock[0]), clock=lambda: clock[0])

    for now in (100.0, 130.0, 159.9, 160.0, 200.0, 220.0):
        clock[0] = now
        chore()

    assert runs == [100.0, 160.0, 220.0]
