"""The Kafka loop (ADR 0037): store, send, wait for the topic to confirm, mark as sent,
and only then mark the batch as read; what it does with Kafka's events and with broken
messages; and that it stops on any failure before marking anything. Kafka and the
database are fakes here; test_service.py runs the whole detector against a real
Redpanda and Postgres."""

from __future__ import annotations

import dataclasses
import json
import threading
from collections import deque
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Literal, cast

import pytest
from confluent_kafka import KafkaError, KafkaException, Message, TopicPartition
from prometheus_client import REGISTRY

from contracts_testing import errors, undeclared_fields
from detector.champion import Champions
from detector.config import Settings
from detector.detect import Detector, WindowLengthChangedError, WindowScore
from detector.lines import Line, from_event
from detector.models import Models
from detector.runner import Every, PublishError, loop, publish, reload
from detector.store import CHUNK
from detector.verdicts import anomaly_of
from detector_testing import (
    MINUTE,
    ORDERS,
    PAYMENTS,
    SEEN,
    SERVICES,
    SF,
    T0,
    event_json,
    line,
    models,
    request,
    window_model,
    window_score,
)
from py_common import progress
from py_common.contracts import Anomaly, IngestProgress, ParsedLogEvent

Delivered = Callable[[KafkaError | None, Message], None]
S = timedelta(seconds=1)
TOPIC = "logs.parsed"


class MemoryStore:
    """The detector's tables, in memory."""

    def __init__(self, timeline: list[str]) -> None:
        self.scores: dict[tuple[datetime, str], WindowScore] = {}
        self.anomalies: dict[str, Anomaly] = {}
        self.sent: set[str] = set()
        self._timeline = timeline

    def save(
        self, scores: Sequence[WindowScore], found: Sequence[Anomaly], scored_at: datetime
    ) -> int:
        for score in scores:
            self.scores.setdefault((score.start, score.service), score)
        new = [anomaly for anomaly in found if anomaly.anomaly_id not in self.anomalies]
        self.anomalies.update((anomaly.anomaly_id, anomaly) for anomaly in new)
        self._timeline.append("store")
        return len(new)

    def unpublished(self, limit: int = CHUNK) -> list[Anomaly]:
        self._timeline.append("outbox")
        waiting = [a for a in self.anomalies.values() if a.anomaly_id not in self.sent]
        return sorted(waiting, key=lambda a: (a.detected_at, a.anomaly_id))[:limit]

    def mark_published(self, anomaly_ids: Sequence[str], published_at: datetime) -> None:
        self.sent.update(anomaly_ids)
        self._timeline.append("marked")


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
            delivered(self._error, Message(topic="anomalies"))
        self._waiting.clear()
        return self._unconfirmed


class Run:
    """The loop with fakes that all write to one timeline, and a detector with stand-in
    models that reads two partitions."""

    def __init__(
        self,
        *batches: list[Message],
        threshold: float = 0.0,
        error: KafkaError | None = None,
        unconfirmed: int = 0,
    ) -> None:
        self.timeline: list[str] = []
        self.stop = threading.Event()
        self.store = MemoryStore(self.timeline)
        self.consumer = FakeConsumer(list(batches), self.stop, self.timeline)
        self.producer = FakeProducer(self.timeline, error, unconfirmed)
        self.detector = Detector(models(threshold=threshold), sources=["0", "1"])

    def __call__(self) -> None:
        settings = Settings(anomalies_topic="anomalies", batch_wait_ms=1)
        chores = [lambda: self.timeline.append("chores")]
        loop(
            settings,
            self.detector,
            self.store,
            self.consumer,
            self.producer,
            self.stop,
            chores,
            clock=lambda: SEEN,
        )


def lines(partition: int, *added: Line) -> list[Message]:
    return [
        Message(topic=TOPIC, partition=partition, offset=n, value=event_json(one))
        for n, one in enumerate(added)
    ]


def eof(partition: int) -> Message:
    return Message(topic=TOPIC, partition=partition, error=KafkaError(KafkaError._PARTITION_EOF))


def a_minute() -> list[Message]:
    """Partition 0: a warm-up line, one in the minute after it, and one late enough to
    close that minute; partition 1 is read to its end (a silent service)."""
    return [
        *lines(0, line(at=T0 + 10 * S), line(at=T0 + 70 * S)),
        eof(1),
        *lines(0, line(at=T0 + 2 * MINUTE + 15 * S)),
    ]


def metric(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


# ---------------------------------------------------------------- the order of a batch


def test_a_batch_is_marked_as_read_only_after_its_anomalies_are_stored_and_confirmed() -> None:
    run = Run(a_minute())

    run()

    # The chores run after the commit, never inside a batch; also after the empty poll.
    assert run.timeline == [
        "store", "outbox", *["produce"] * 3, "flush", "marked", "commit", "chores", "chores",
    ]  # fmt: skip
    assert {topic for topic, _, _ in run.producer.sent} == {"anomalies"}
    assert {key for _, key, _ in run.producer.sent} == {ORDERS.encode(), PAYMENTS.encode(),
                                                         SF.encode()}  # fmt: skip
    for _, _, value in run.producer.sent:
        sent = json.loads(value)
        assert errors("anomalies", sent) == []
        assert undeclared_fields("anomalies", sent) == set()
        assert (sent["kind"], sent["start"]) == ("window", "2026-12-21T10:01:00Z")
    assert run.store.sent == set(run.store.anomalies)
    assert len(run.store.scores) == 3


def test_scores_without_an_anomaly_are_stored_and_nothing_is_sent() -> None:
    run = Run(a_minute(), threshold=1e9)

    run()

    assert run.timeline == ["store", "commit", "chores", "chores"]
    assert run.producer.sent == []
    assert len(run.store.scores) == 3


def test_a_batch_without_verdicts_is_still_marked_as_read() -> None:
    run = Run(lines(0, line(at=T0 + 10 * S)))

    run()

    assert run.timeline == ["commit", "chores", "chores"]


def test_events_alone_leave_nothing_to_mark_as_read() -> None:
    # Committing with nothing new read is an error in librdkafka (no offset stored).
    run = Run([eof(0), eof(1)])

    run()

    assert run.timeline == ["chores", "chores"]


def test_each_partition_is_one_of_the_cores_sources() -> None:
    # Partition 1 is neither heard from nor caught up: nothing may be judged yet.
    run = Run(lines(0, line(at=T0 + 10 * S), line(at=T0 + 70 * S), line(at=T0 + 3 * MINUTE)))

    run()

    assert "store" not in run.timeline
    assert run.detector.waiting == 3
    run = Run(
        lines(0, line(at=T0 + 10 * S), line(at=T0 + 70 * S), line(at=T0 + 3 * MINUTE)),
        lines(1, line(ORDERS, "x", at=T0 + 20 * S)),
        [eof(1)],
    )

    run()

    # Partition 0 alone holds the clock now, at 3 minutes: the minute of 1 closes.
    assert {start for start, _ in run.store.scores} == {T0 + MINUTE}


# ---------------------------------------------------------------- failures


def test_a_delivery_error_stops_before_anything_is_marked() -> None:
    run = Run(a_minute(), error=KafkaError(KafkaError._MSG_TIMED_OUT))

    with pytest.raises(PublishError, match=r"3 anomalies refused by anomalies.*_MSG_TIMED_OUT"):
        run()

    assert run.timeline[-1] == "flush"  # not marked as sent, nor the batch as read
    assert run.store.sent == set()
    assert len(run.store.anomalies) == 3  # stored: the next start sends them


def test_anomalies_not_confirmed_in_time_stop_before_anything_is_marked() -> None:
    run = Run(a_minute(), unconfirmed=2)

    with pytest.raises(PublishError, match=r"2 anomalies not confirmed by anomalies"):
        run()

    assert run.timeline[-1] == "flush"


def test_a_full_local_queue_waits_and_sends_again() -> None:
    run = Run(a_minute())
    run.producer.full_once = True

    run()

    assert run.timeline[:4] == ["store", "outbox", "poll", "produce"]
    assert len(run.producer.sent) == 3


def test_a_message_that_breaks_the_contract_is_skipped_and_counted() -> None:
    before = metric("detector_invalid_messages_total")
    broken = json.loads(event_json(line(at=T0 + 20 * S)))
    broken["event_id"] = "not hex"
    batch = [
        Message(topic=TOPIC, partition=0, offset=0, value=b"not json"),
        Message(topic=TOPIC, partition=0, offset=1, value=json.dumps(broken).encode()),
        Message(topic=TOPIC, partition=0, offset=2, value=None),
        *lines(0, line(at=T0 + 30 * S)),
    ]
    run = Run(batch)

    run()

    assert metric("detector_invalid_messages_total") == before + 3
    assert run.detector.stats.lines == 1
    assert "commit" in run.timeline  # otherwise one bad message would be read forever


def test_a_progress_marker_is_not_a_line() -> None:
    """log-ingestor's markers (ADR 0039) are skipped quietly, not counted as broken."""
    marker = Message(
        topic=TOPIC,
        partition=0,
        offset=0,
        value=IngestProgress(latest=T0).model_dump_json().encode(),
        headers=progress.HEADERS,
    )
    invalid = metric("detector_invalid_messages_total")
    run = Run([marker, *lines(0, line(at=T0 + 10 * S))])

    run()

    assert run.detector.stats.lines == 1
    assert metric("detector_invalid_messages_total") == invalid


def test_a_passing_kafka_error_is_skipped() -> None:
    passing = Message(topic=TOPIC, partition=0, error=KafkaError(KafkaError._TRANSPORT))
    run = Run([passing, *a_minute()])

    run()

    assert len(run.store.scores) == 3


def test_a_fatal_kafka_error_stops_the_loop() -> None:
    fatal = Message(topic=TOPIC, partition=0, error=KafkaError(KafkaError._FATAL, "fenced",
                                                               fatal=True))  # fmt: skip
    run = Run([fatal, *a_minute()])

    with pytest.raises(KafkaException, match="fenced"):
        run()

    assert run.timeline == []


# ---------------------------------------------------------------- the outbox


def test_the_outbox_is_sent_a_chunk_at_a_time() -> None:
    timeline: list[str] = []
    store = MemoryStore(timeline)
    scores = [
        window_score(start=T0 + n * MINUTE, end=T0 + (n + 1) * MINUTE)
        for n in range(2 * CHUNK + 500)
    ]
    store.save([], [a for s in scores if (a := anomaly_of(s, SEEN)) is not None], SEEN)
    producer = FakeProducer(timeline)

    assert publish(store, producer, "anomalies", clock=lambda: SEEN) == 2 * CHUNK + 500

    assert timeline.count("outbox") == 3  # the third chunk is short: no fourth read
    assert timeline.count("marked") == 3
    assert len({value for _, _, value in producer.sent}) == 2 * CHUNK + 500
    assert store.sent == set(store.anomalies)


def test_an_empty_outbox_sends_nothing() -> None:
    timeline: list[str] = []

    assert publish(MemoryStore(timeline), FakeProducer(timeline), "anomalies") == 0

    assert timeline == ["outbox"]


# ---------------------------------------------------------------- metrics and helpers


def test_the_metrics_follow_the_cores_counts() -> None:
    names = ("detector_lines_total", "detector_windows_scored_total",
             "detector_anomalies_published_total")  # fmt: skip
    before = {name: metric(name) for name in names}
    window_alerts = metric("detector_anomalies_total", kind="window")
    run = Run(a_minute())

    run()

    assert metric("detector_lines_total") == before["detector_lines_total"] + 3
    assert metric("detector_windows_scored_total") == before["detector_windows_scored_total"] + 3
    assert metric("detector_anomalies_total", kind="window") == window_alerts + 3
    published = before["detector_anomalies_published_total"] + 3
    assert metric("detector_anomalies_published_total") == published
    assert metric("detector_window_score", service=SF) == 2.0  # the stand-in sums the row
    assert metric("detector_open_windows") == 1.0  # the minute of 2:15
    assert run.detector.watermark is not None
    assert metric("detector_watermark_timestamp_seconds") == run.detector.watermark.timestamp()


def test_a_message_reads_back_as_the_line_it_was_made_from() -> None:
    made = [
        line(at=T0 + 10 * S, trace_id="ab" * 16),
        request(SF, "POST", "/checkout", 503, at=T0, duration_ms=12.5),
        line(PAYMENTS, "panic", severity=None),
    ]

    for one in made:
        event = ParsedLogEvent.model_validate_json(event_json(one), strict=True)
        assert from_event(event) == one


def test_a_chore_runs_at_once_then_when_it_is_due_again() -> None:
    clock = [100.0]
    runs: list[float] = []
    chore = Every(60.0, lambda: runs.append(clock[0]), clock=lambda: clock[0])

    for now in (100.0, 130.0, 159.9, 160.0, 200.0, 220.0):
        clock[0] = now
        chore()

    assert runs == [100.0, 160.0, 220.0]


# ---------------------------------------------------------------- reloading


class Moved:
    """Stands in for Champions: check() gives `models` once (the alias moved), then None."""

    def __init__(self, models: Models | None) -> None:
        self.models = models

    def check(self, running: Models) -> Models | None:
        new, self.models = self.models, None
        return new


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_reload_swaps_in_the_new_version_and_says_so() -> None:
    detector = Detector(models())
    trace_version = detector.models.trace_version
    new = dataclasses.replace(
        detector.models, windows=window_model({s: [] for s in SERVICES}, 5.0), window_version=7
    )
    reloads = {
        m: sample("detector_model_reloads_total", model=m) for m in ("shop_windows", "shop_traces")
    }

    reload(cast(Champions, Moved(new)), detector)

    assert detector.models is new
    assert sample("detector_model_version", model="shop_windows") == 7
    assert sample("detector_model_version", model="shop_traces") == trace_version
    assert sample("detector_window_threshold", service=ORDERS) == 5.0
    assert (
        sample("detector_model_reloads_total", model="shop_windows") == reloads["shop_windows"] + 1
    )
    assert sample("detector_model_reloads_total", model="shop_traces") == reloads["shop_traces"]


def test_reload_without_a_new_version_changes_nothing() -> None:
    detector = Detector(models())
    running = detector.models

    reload(cast(Champions, Moved(None)), detector)

    assert detector.models is running


def test_a_window_model_of_another_length_stops_the_detector() -> None:
    """Only a restart can take it (ADR 0038): the minutes already open are 60 s ones."""
    detector = Detector(models())
    running = detector.models
    new = dataclasses.replace(
        running, windows=window_model({s: [] for s in SERVICES}, window_s=120)
    )

    with pytest.raises(WindowLengthChangedError):
        reload(cast(Champions, Moved(new)), detector)

    assert detector.models is running
