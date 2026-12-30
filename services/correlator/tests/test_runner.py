"""The Kafka loop (ADR 0041): store a batch's changes, then mark it as read; drop repeats
by anomaly ID; skip broken messages; and stop on any failure before marking anything.
Kafka and the database are fakes here; test_service.py runs the whole correlator against
a real Redpanda and Postgres."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Collection
from datetime import datetime
from typing import Literal
from unittest.mock import Mock

import pytest
from confluent_kafka import KafkaError, KafkaException, Message, TopicPartition
from prometheus_client import REGISTRY

from correlator import runner
from correlator.config import Settings
from correlator.correlate import Changes, Correlator, Incident
from correlator.runner import Every, loop, places
from correlator_testing import MINUTE, NOW, ORDERS, PAYMENTS, T0, marker_json, trace, window
from py_common import progress
from py_common.contracts import Anomaly

TOPIC = "anomalies"


class MemoryStore:
    """The correlator's tables, in memory."""

    def __init__(self, timeline: list[str], fail: Exception | None = None) -> None:
        self.incidents: dict[str, Incident] = {}
        self.links: dict[str, str] = {}  # anomaly ID: incident ID
        self.events: list[tuple[str, str]] = []  # (incident ID, kind)
        self._timeline = timeline
        self._fail = fail

    def known(self, anomaly_ids: Collection[str]) -> set[str]:
        self._timeline.append("known")
        return {anomaly_id for anomaly_id in anomaly_ids if anomaly_id in self.links}

    def save(self, changes: Changes) -> None:
        self._timeline.append("save")
        if self._fail is not None:
            raise self._fail
        self.incidents.update(changes.incidents)
        for link in changes.links:
            assert link.anomaly.anomaly_id not in self.links, "a repeat was taken"
            self.links[link.anomaly.anomaly_id] = link.incident_id
        self.events += [(event.incident_id, event.kind) for event in changes.events]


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


class Run:
    """The loop with fakes that all write to one timeline."""

    def __init__(self, *batches: list[Message], fail: Exception | None = None) -> None:
        self.timeline: list[str] = []
        self.stop = threading.Event()
        self.store = MemoryStore(self.timeline, fail)
        self.consumer = FakeConsumer(list(batches), self.stop, self.timeline)
        self.correlator = Correlator(clock=lambda: NOW)

    def __call__(self) -> None:
        settings = Settings(batch_wait_ms=1)
        loop(
            settings,
            self.correlator,
            self.store,
            self.consumer,
            self.stop,
            [lambda: self.timeline.append("chores")],
            on_events=lambda: self.timeline.append("events stored"),
        )


def found(*anomalies: Anomaly) -> list[Message]:
    return [
        Message(topic=TOPIC, partition=0, offset=n, value=anomaly.model_dump_json().encode())
        for n, anomaly in enumerate(anomalies)
    ]


def marker(judged_until: datetime) -> Message:
    return Message(
        topic=TOPIC, partition=0, value=marker_json(judged_until), headers=progress.HEADERS
    )


def counted(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_a_batch_is_stored_before_it_is_marked_as_read() -> None:
    first = window(ORDERS, minute=1)
    run = Run(found(first, window(PAYMENTS, minute=1)), [marker(T0 + 5 * MINUTE)])

    run()

    assert run.timeline == [
        "known", "save", "events stored", "commit", "chores",
        "save", "events stored", "commit", "chores",  # a marker: no anomaly to look up
        "chores",  # the empty poll that ends the run
    ]  # fmt: skip
    assert run.store.events == [(first.anomaly_id, "opened"), (first.anomaly_id, "resolved")]
    assert run.store.incidents[first.anomaly_id].services == [ORDERS, PAYMENTS]


def test_anomalies_and_markers_are_taken_in_the_topic_order() -> None:
    first, second = window(ORDERS, minute=1), window(ORDERS, minute=7)
    run = Run([*found(first), marker(T0 + 5 * MINUTE), *found(second)])

    run()

    assert run.store.events == [
        (first.anomaly_id, "opened"),
        (first.anomaly_id, "resolved"),
        (second.anomaly_id, "opened"),
    ]


def test_repeats_are_dropped_within_a_batch_and_across_batches() -> None:
    first, second = window(ORDERS, minute=1), trace()
    before = counted("correlator_duplicate_anomalies_total")
    run = Run(found(first, second, first), found(second))

    run()

    assert run.store.links == {first.anomaly_id: first.anomaly_id,
                               second.anomaly_id: first.anomaly_id}  # fmt: skip
    assert run.store.incidents[first.anomaly_id].windows == 1
    assert counted("correlator_duplicate_anomalies_total") - before == 2
    assert run.timeline[:5] == ["known", "save", "events stored", "commit", "chores"]
    assert run.timeline[5:8] == ["known", "commit", "chores"]  # nothing new to store


def test_anomalies_that_change_no_event_do_not_wake_the_notifier() -> None:
    run = Run(found(window(ORDERS, minute=1)), found(window(ORDERS, minute=2)))

    run()

    assert run.timeline[:5] == ["known", "save", "events stored", "commit", "chores"]
    assert run.timeline[5:9] == ["known", "save", "commit", "chores"]  # joined, no event


def test_a_batch_of_markers_alone_stores_nothing_but_is_marked_as_read() -> None:
    run = Run([marker(T0 + MINUTE), marker(T0 + 2 * MINUTE)])

    run()

    assert run.timeline[:2] == ["commit", "chores"]
    assert run.correlator.judged_until == T0 + 2 * MINUTE
    assert counted("correlator_judged_until_timestamp_seconds") == (T0 + 2 * MINUTE).timestamp()


def test_broken_messages_are_counted_and_skipped() -> None:
    first = window()
    broken = [
        Message(topic=TOPIC, partition=0, offset=1, value=b'{"anomaly_id": "x"}'),
        Message(topic=TOPIC, partition=0, offset=2, value=b"{}", headers=progress.HEADERS),
        Message(topic=TOPIC, partition=0, offset=3, value=None),
    ]
    before = counted("correlator_invalid_messages_total")

    run = Run([*broken, *found(first), marker(T0 + 10 * MINUTE)])
    run()

    assert counted("correlator_invalid_messages_total") - before == 3
    assert run.store.events == [(first.anomaly_id, "opened"), (first.anomaly_id, "resolved")]


def test_kafka_events_alone_leave_nothing_to_mark_as_read() -> None:
    passing = Message(topic=TOPIC, partition=0, error=KafkaError(KafkaError._TRANSPORT))
    run = Run([passing])

    run()

    assert run.timeline == ["chores", "chores"]


def test_a_fatal_kafka_error_stops_it_before_anything_is_marked() -> None:
    fatal = Message(topic=TOPIC, partition=0, error=KafkaError(KafkaError._FATAL, "fenced",
                                                               fatal=True))  # fmt: skip
    run = Run([*found(window()), fatal])

    with pytest.raises(KafkaException):
        run()

    assert run.timeline == []


def test_a_database_failure_stops_it_before_the_batch_is_marked_as_read() -> None:
    run = Run(found(window()), fail=OSError("platform-db went away"))

    with pytest.raises(OSError, match="went away"):
        run()

    assert run.timeline == ["known", "save"]


def test_the_open_incident_shows_in_the_metrics() -> None:
    run = Run(found(window(ORDERS, lines=0)))

    run()

    assert counted("correlator_open_incidents", severity="critical") == 1
    assert counted("correlator_open_incidents", severity="minor") == 0


def test_a_chore_runs_at_once_then_no_more_often_than_asked() -> None:
    now = [0.0]
    calls: list[float] = []
    chore = Every(5.0, lambda: calls.append(now[0]), clock=lambda: now[0])

    for now[0] in (0.0, 1.0, 4.9, 5.0, 6.0, 10.5):
        chore()

    assert calls == [0.0, 5.0, 10.5]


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
