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
from unittest.mock import Mock

import pytest
from confluent_kafka import KafkaError, KafkaException, Message, TopicPartition
from prometheus_client import REGISTRY

from contracts_testing import errors, undeclared_fields
from detector import metrics, runner
from detector.champion import Champions
from detector.config import Settings
from detector.detect import Detector, WindowLengthChangedError, WindowScore
from detector.drift import SCORES_OVER, Drift, DriftWatch, divergence
from detector.lines import Line, from_event
from detector.model_events import ModelEvent
from detector.models import Models, Normal
from detector.runner import (
    Every,
    PublishError,
    follow_challengers,
    forget,
    judge_beside,
    loop,
    places,
    publish,
    reload,
)
from detector.shadow import Shadow, ShadowMinute
from detector.store import CHUNK
from detector.training import TrainingMinute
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
from py_common.contracts import Anomaly, DetectorProgress, IngestProgress, ParsedLogEvent

Delivered = Callable[[KafkaError | None, Message], None]
S = timedelta(seconds=1)
TOPIC = "logs.parsed"


class MemoryStore:
    """The detector's tables, in memory."""

    def __init__(self, timeline: list[str]) -> None:
        self.scores: dict[tuple[datetime, str], WindowScore] = {}
        self.anomalies: dict[str, Anomaly] = {}
        self.sent: set[str] = set()
        self.training: list[TrainingMinute] = []
        self._timeline = timeline

    def save(
        self,
        scores: Sequence[WindowScore],
        found: Sequence[Anomaly],
        scored_at: datetime,
        training: Sequence[TrainingMinute] = (),
    ) -> int:
        self.training += training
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
        self.sent: list[tuple[str, bytes | None, bytes]] = []  # anomalies
        self.markers: list[DetectorProgress] = []  # progress markers (ADR 0040)
        self.full_once = False  # the first produce finds the local queue full
        self._waiting: list[Delivered] = []
        self._timeline = timeline
        self._error = error
        self._unconfirmed = unconfirmed

    def produce(
        self,
        topic: str,
        *,
        value: bytes,
        key: bytes | None = None,
        headers: progress.Headers | None = None,
        on_delivery: Delivered,
    ) -> None:
        if self.full_once:
            self.full_once = False
            raise BufferError("Local: Queue full")
        if progress.is_progress(headers):
            assert key is None
            self.markers.append(DetectorProgress.model_validate_json(value, strict=True))
            self._timeline.append("marker")
        else:
            self.sent.append((topic, key, value))
            self._timeline.append("produce")
        self._waiting.append(on_delivery)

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
        self.detector = Detector(
            models(threshold=threshold), sources=["0", "1"], keep_training=True
        )
        self.beside: list[tuple[datetime, list[str]]] = []  # a minute, and what was done by then

    def __call__(self) -> None:
        settings = Settings(anomalies_topic="anomalies", batch_wait_ms=1)
        chores = [lambda: self.timeline.append("chores")]
        loop(
            settings,
            self.detector,
            DriftWatch(self.detector.models),
            self.store,
            self.consumer,
            self.producer,
            self.stop,
            chores,
            clock=lambda: SEEN,
            beside=self._judge_beside,
        )

    def _judge_beside(self, minutes: Sequence[TrainingMinute]) -> None:
        self.beside += [(minute.start, list(self.timeline)) for minute in minutes]


def lines(partition: int, *added: Line) -> list[Message]:
    return [
        Message(topic=TOPIC, partition=partition, offset=n, value=event_json(one))
        for n, one in enumerate(added)
    ]


def marker(partition: int, latest: datetime) -> Message:
    """log-ingestor's progress marker (ADR 0039)."""
    value = IngestProgress(latest=latest).model_dump_json().encode()
    return Message(topic=TOPIC, partition=partition, value=value, headers=progress.HEADERS)


def markers(latest: datetime) -> list[Message]:
    """The markers log-ingestor sends after a batch: one in each partition."""
    return [marker(0, latest), marker(1, latest)]


def passing(partition: int) -> Message:
    """A Kafka error that librdkafka deals with by itself."""
    return Message(topic=TOPIC, partition=partition, error=KafkaError(KafkaError._TRANSPORT))


def a_minute() -> list[Message]:
    """Two of log-ingestor's batches. Partition 0: a warm-up line and one in the minute
    after it, then one late enough to close that minute; partition 1 has no lines (a
    silent service), only the markers."""
    return [
        *lines(0, line(at=T0 + 10 * S), line(at=T0 + 70 * S)),
        *markers(T0 + 70 * S),
        *lines(0, line(at=T0 + 2 * MINUTE + 15 * S)),
        *markers(T0 + 2 * MINUTE + 15 * S),
    ]


def metric(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


# ---------------------------------------------------------------- the order of a batch


def test_a_batch_is_marked_as_read_only_after_its_anomalies_are_stored_and_confirmed() -> None:
    run = Run(a_minute())

    run()

    # The chores run after the commit, never inside a batch; also after the empty poll.
    # The progress marker comes after the anomalies, before the commit (ADR 0040).
    assert run.timeline == [
        "store", "outbox", *["produce"] * 3, "flush", "marked", "marker", "flush", "commit",
        "chores", "chores",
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

    assert run.timeline == ["store", "marker", "flush", "commit", "chores", "chores"]
    assert run.producer.sent == []
    assert len(run.store.scores) == 3


def test_a_minute_is_stored_for_the_training_once_its_traces_are_judged_too() -> None:
    """5 s after its scores: by a batch that may bring no verdict of its own."""
    run = Run(
        a_minute(),  # until 2:15: the scores
        markers(T0 + 2 * MINUTE + 20 * S),
    )

    run()

    assert [m.start for m in run.store.training] == [T0 + MINUTE]
    assert [w.service for w in run.store.training[0].windows] == sorted(SERVICES)
    # Each stored before its batch was marked as read.
    steps = [step for step in run.timeline if step in ("store", "commit")]
    assert steps == ["store", "commit"] * 2


def test_the_challengers_get_a_final_minute_once_everything_else_is_done() -> None:
    """After its anomalies are sent and its lines marked as read, and only then."""
    run = Run([*a_minute(), *markers(T0 + 2 * MINUTE + 20 * S)], a_minute())

    run()

    [(minute, done)] = run.beside  # the second batch made no minute final
    assert minute == T0 + MINUTE
    assert done == [
        "store", "outbox", *["produce"] * 3, "flush", "marked", "marker", "flush", "commit",
    ]  # fmt: skip


def test_what_is_too_old_for_the_training_is_deleted() -> None:
    asked: list[datetime] = []

    class Minutes:
        def drop_training(self, before: datetime) -> int:
            asked.append(before)
            return 3

    forget(Minutes(), 28, clock=lambda: SEEN)

    assert asked == [SEEN - timedelta(days=28)]


def test_a_batch_without_verdicts_is_still_marked_as_read() -> None:
    run = Run(lines(0, line(at=T0 + 10 * S)))

    run()

    assert run.timeline == ["commit", "chores", "chores"]


def test_kafka_events_alone_leave_nothing_to_mark_as_read() -> None:
    # Committing with nothing new read is an error in librdkafka (no offset stored).
    run = Run([passing(0), passing(1)])

    run()

    assert run.timeline == ["chores", "chores"]


def test_each_partition_is_one_of_the_cores_sources() -> None:
    # Partition 1 has given neither a line nor a marker: nothing may be judged yet.
    run = Run(lines(0, line(at=T0 + 10 * S), line(at=T0 + 70 * S), line(at=T0 + 3 * MINUTE)))

    run()

    assert "store" not in run.timeline
    assert run.detector.waiting == 3
    run = Run(
        lines(0, line(at=T0 + 10 * S), line(at=T0 + 70 * S), line(at=T0 + 3 * MINUTE)),
        lines(1, line(ORDERS, "x", at=T0 + 20 * S)),
        [marker(1, T0 + 3 * MINUTE)],
    )

    run()

    # Partition 1's marker moves it on to 3 minutes, where partition 0 is: the minute of 1
    # closes.
    assert {start for start, _ in run.store.scores} == {T0 + MINUTE}


def test_a_progress_marker_follows_its_anomalies_once_judged_time_enters_a_new_minute() -> None:
    """ADR 0040: judged until = min(the windows closed, the watermark - 5 s for traces)."""
    later = [T0 + 2 * MINUTE + 20 * S, T0 + 2 * MINUTE + 30 * S, T0 + 3 * MINUTE + 20 * S]
    run = Run(a_minute(), *([*lines(0, line(at=at)), *markers(at)] for at in later))

    run()

    assert [m.judged_until for m in run.producer.markers] == [
        T0 + MINUTE + 55 * S,  # the watermark at 2:00, less 5 s for traces
        T0 + 2 * MINUTE,  # the minute of 1 is closed, and 2:05 - 5 s
        # 2:30 gave nothing new: still in the minute of 2
        T0 + 3 * MINUTE,  # the minute of 2 is closed
    ]
    anomalies = ["store", "outbox", *["produce"] * 3, "flush", "marked"]
    assert run.timeline == [
        *anomalies, "marker", "flush", "commit", "chores",
        "store", "marker", "flush", "commit", "chores",  # the minute of 1, for the training
        "commit", "chores",
        *anomalies, "marker", "flush", "commit", "chores",
        "chores",
    ]  # fmt: skip


def test_no_progress_marker_before_the_clock_starts() -> None:
    # Partition 1 has given nothing: the clock has not started.
    run = Run(lines(0, line(at=T0 + 10 * S), line(at=T0 + 3 * MINUTE)))

    run()

    assert run.producer.markers == []


# ---------------------------------------------------------------- failures


def test_a_delivery_error_stops_before_anything_is_marked() -> None:
    run = Run(a_minute(), error=KafkaError(KafkaError._MSG_TIMED_OUT))

    with pytest.raises(PublishError, match=r"3 anomalies refused by anomalies.*_MSG_TIMED_OUT"):
        run()

    assert run.timeline[-1] == "flush"  # not marked as sent, nor the batch as read
    assert run.store.sent == set()
    assert len(run.store.anomalies) == 3  # stored: the next start sends them


def test_a_progress_marker_not_confirmed_stops_before_the_batch_is_marked_as_read() -> None:
    run = Run(a_minute(), threshold=1e9, error=KafkaError(KafkaError._MSG_TIMED_OUT))

    with pytest.raises(PublishError, match=r"1 progress markers refused by anomalies"):
        run()

    assert run.timeline[-2:] == ["marker", "flush"]  # the batch is not marked as read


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
        # Progress markers without a time zone, and without a value.
        Message(topic=TOPIC, partition=1, value=b'{"latest": "2026-12-21T10:00:00"}',
                headers=progress.HEADERS),
        Message(topic=TOPIC, partition=1, value=None, headers=progress.HEADERS),
        *lines(0, line(at=T0 + 30 * S)),
    ]  # fmt: skip
    run = Run(batch)

    run()

    assert metric("detector_invalid_messages_total") == before + 5
    assert run.detector.stats.lines == 1
    assert run.detector.watermark is None  # partition 1 was not heard from
    assert "commit" in run.timeline  # otherwise one bad message would be read forever


def test_a_progress_marker_moves_its_partition_on_and_is_not_a_line() -> None:
    taken = metric("detector_progress_markers_total")
    invalid = metric("detector_invalid_messages_total")
    run = Run(
        [
            *lines(0, *(line(at=T0 + n * S) for n in (10, 70, 135))),
            marker(1, T0 + 135 * S),
        ]
    )

    run()

    assert run.detector.stats.lines == 3
    assert run.detector.watermark == T0 + 2 * MINUTE
    assert {start for start, _ in run.store.scores} == {T0 + MINUTE}
    assert metric("detector_progress_markers_total") == taken + 1
    assert metric("detector_invalid_messages_total") == invalid


def test_a_passing_kafka_error_is_skipped() -> None:
    run = Run([passing(0), *a_minute()])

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


def test_the_metrics_say_how_far_the_shop_has_moved_from_the_training() -> None:
    """Six hours of a minute's lines each, half of them unknown to the model."""
    known = f"{SF} | info | cart created"
    normal = Normal(lines={known: 10}, score_edges=(0.5,), score_minutes=(5, 5))
    run = Run(
        [
            one
            for i in range(SCORES_OVER // MINUTE + 1)
            for at in [T0 + i * MINUTE]
            for one in [*lines(0, line(SF, "cart created", at=at), line(SF, "x", at=at)),
                        *markers(at)]
        ],
        markers(T0 + SCORES_OVER + 2 * MINUTE),
    )  # fmt: skip
    windows = window_model({SF: [known]}, threshold=1e9)
    windows = dataclasses.replace(
        windows, services={SF: dataclasses.replace(windows.services[SF], normal=normal)}
    )
    run.detector.swap(dataclasses.replace(run.detector.models, windows=windows))
    metrics.drift({SF: Drift(None, None)})  # nothing from another test

    run()

    assert metric("detector_drift_lines", service=SF) == pytest.approx(divergence([1, 0], [1, 1]))
    assert metric("detector_drift_scores", service=SF) == divergence([1, 1], [0, 1])


def test_a_number_that_is_not_known_any_more_is_not_shown() -> None:
    metrics.drift({SF: Drift(0.25, 0.5), ORDERS: Drift(0.0, None)})
    metrics.drift({SF: Drift(None, 0.75), ORDERS: Drift(None, None)})  # twice none is fine

    def shown(name: str, service: str) -> float | None:
        return REGISTRY.get_sample_value(name, {"service": service})

    assert shown("detector_drift_lines", SF) is None
    assert shown("detector_drift_scores", SF) == 0.75
    assert shown("detector_drift_lines", ORDERS) is None
    assert shown("detector_drift_scores", ORDERS) is None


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
    """Stands in for Champions: check() gives `models` once (the alias moved), then None;
    take_events() gives `events` once."""

    def __init__(self, models: Models | None, events: Sequence[ModelEvent] = ()) -> None:
        self.models = models
        self.events = list(events)

    def check(self, running: Models) -> Models | None:
        new, self.models = self.models, None
        return new

    def take_events(self) -> list[ModelEvent]:
        events, self.events = self.events, []
        return events


class Told:
    """Stands in for the store's model_events."""

    def __init__(self) -> None:
        self.saved: list[ModelEvent] = []

    def save_model_events(self, events: Sequence[ModelEvent]) -> None:
        self.saved.extend(events)


SWAPPED = ModelEvent(T0, "shop_windows", "swapped", 7, "a" * 64, previous=1)
REFUSED = ModelEvent(T0, "shop_traces", "refused", 3, "b" * 64, detail="VersionError: x")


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

    told = Told()
    reload(cast(Champions, Moved(new, [SWAPPED])), detector, told)

    assert detector.models is new
    assert told.saved == [SWAPPED]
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

    told = Told()
    reload(cast(Champions, Moved(None)), detector, told)

    assert detector.models is running
    assert told.saved == []


def test_a_version_refused_without_a_swap_is_still_stored() -> None:
    detector = Detector(models())
    running = detector.models
    told = Told()

    reload(cast(Champions, Moved(None, [REFUSED])), detector, told)

    assert detector.models is running
    assert told.saved == [REFUSED]


def test_a_window_model_of_another_length_stops_the_detector() -> None:
    """Only a restart can take it (ADR 0038): the minutes already open are 60 s ones."""
    detector = Detector(models())
    running = detector.models
    new = dataclasses.replace(
        running, windows=window_model({s: [] for s in SERVICES}, window_s=120)
    )

    told = Told()

    with pytest.raises(WindowLengthChangedError):
        reload(cast(Champions, Moved(new, [SWAPPED])), detector, told)

    assert detector.models is running
    assert told.saved == []  # it never ran; the restart stores what it loads


# ---------------------------------------------------------------- the challengers


class OnTrial:
    """Stands in for Shadow: a challenger that says the same of every minute."""

    def __init__(self) -> None:
        self.checked: list[Models] = []
        self.events: list[ModelEvent] = []

    def check(self, running: Models) -> None:
        self.checked.append(running)
        self.events.append(SHADOW)

    def judge(self, running: Models, minutes: Sequence[TrainingMinute]) -> list[ShadowMinute]:
        self.events.append(REFUSED)
        return [
            ShadowMinute(m.start, "shop_windows", 8, running.window_version or 0,
                         m.start + MINUTE, 3, 1, 0, 0.1)
            for m in minutes
        ]  # fmt: skip

    def take_events(self) -> list[ModelEvent]:
        events, self.events = self.events, []
        return events


SHADOW = ModelEvent(T0, "shop_windows", "shadow", 8, "c" * 64, detail="beside version 2")


class ToldMore(Told):
    def __init__(self) -> None:
        super().__init__()
        self.shadow: list[ShadowMinute] = []

    def save_shadow(self, minutes: Sequence[ShadowMinute]) -> None:
        self.shadow.extend(minutes)


def test_what_happens_to_the_challengers_is_stored() -> None:
    detector, shadow, told = Detector(models()), OnTrial(), ToldMore()

    follow_challengers(cast(Shadow, shadow), detector, told)

    assert shadow.checked == [detector.models]
    assert told.saved == [SHADOW]

    judge_beside(cast(Shadow, shadow), detector, told, [TrainingMinute(T0, (), ())])

    assert [(m.start_at, m.version, m.champion_version) for m in told.shadow] == [(T0, 8, 2)]
    assert told.saved == [SHADOW, REFUSED]  # one that failed while judging


class FakePositions:
    """Kafka's answers to where a group has read to, one after the other; the last one stays."""

    def __init__(self, *answers: dict[int, int] | KafkaError) -> None:
        self._answers = list(answers)
        self.asked = 0

    def committed(self, partitions: list[TopicPartition], timeout: float) -> list[TopicPartition]:
        self.asked += 1
        answer = self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]
        if isinstance(answer, KafkaError):
            raise KafkaException(answer)
        return [TopicPartition(p.topic, p.partition, answer[p.partition]) for p in partitions]

    def get_watermark_offsets(self, partition: TopicPartition, timeout: float) -> tuple[int, int]:
        return 100 + partition.partition, 200 + partition.partition


NOT_READY = KafkaError(KafkaError.NOT_COORDINATOR)
NOTHING_MARKED = -1001


def read_on(kafka: FakePositions, start_from: Literal["latest", "earliest"]) -> list[int]:
    found = places(kafka, "a.topic", [0, 1], start_from, threading.Event())
    assert [(p.topic, p.partition) for p in found] == [("a.topic", 0), ("a.topic", 1)]
    return [p.offset for p in found]


@pytest.mark.parametrize(("start_from", "offset"), [("earliest", 101), ("latest", 201)])
def test_it_reads_on_after_what_is_marked_or_from_where_a_new_group_starts(
    start_from: Literal["latest", "earliest"], offset: int
) -> None:
    assert read_on(FakePositions({0: 0, 1: NOTHING_MARKED}), start_from) == [0, offset]


def test_it_asks_again_while_kafka_is_not_ready_to_say_where(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "ASK_AGAIN_S", 0.0)
    kafka = FakePositions(NOT_READY, NOT_READY, {0: 7, 1: 8})
    assert read_on(kafka, "latest") == [7, 8]
    assert kafka.asked == 3


def test_it_stops_if_kafka_never_says_where_to_read_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The service starts again then, and says so; reading nothing would look like peace."""
    monkeypatch.setattr(runner, "ASK_AGAIN_S", 0.0)
    monkeypatch.setattr(runner, "READY_WITHIN_S", 0.05)
    with pytest.raises(KafkaException, match="NOT_COORDINATOR"):
        read_on(FakePositions(NOT_READY), "latest")


def test_an_error_about_one_partition_is_no_position() -> None:
    class OneRefused(FakePositions):
        def committed(
            self, partitions: list[TopicPartition], timeout: float
        ) -> list[TopicPartition]:
            found = super().committed(partitions, timeout)
            if self.asked == 1:
                refused = Mock(spec=TopicPartition, partition=1, offset=5, error=NOT_READY)
                return [found[0], refused]
            return found

    kafka = OneRefused({0: 7, 1: 8})
    assert read_on(kafka, "latest") == [7, 8]
    assert kafka.asked == 2


def test_told_to_stop_it_does_not_wait_for_kafka() -> None:
    stop = threading.Event()
    stop.set()
    assert places(FakePositions(NOT_READY), "a.topic", [0], "latest", stop) == []
