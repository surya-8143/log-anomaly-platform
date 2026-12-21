"""The whole detector against a real Redpanda and a real Postgres (Testcontainers), with
models trained by logad: what ADR 0037 promises, end to end. Each test gets its own
topics (logs.parsed with three partitions, as in Compose); the database is emptied
after each one.

The lines are made-up shop traffic with faults, sent keyed by service as log-ingestor
sends them. The detector's verdicts are compared with the core's (detect.py) on the same
lines read in time order from one place: reading three partitions at their own speeds
must change nothing. A run lasts until the detector's clock (its watermark metric)
reaches where the core's ended, so a wrong verdict shows as a difference, not a wait.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest
from confluent_kafka import Producer
from prometheus_client import REGISTRY

from contracts_testing import errors, undeclared_fields
from detector import metrics
from detector.config import Settings
from detector.detect import Detector, Finding, WindowScore
from detector.lines import Line
from detector.models import Models
from detector.runner import TopicError, serve
from detector.store import Store
from detector.verdicts import anomaly_of
from detector_testing import (
    MINUTE,
    SEEN,
    T0,
    RunningDetector,
    Trained,
    event_json,
    lines_of,
    shop_rows,
    trace_anomaly,
    window_score,
)
from ingestor_testing import Database, Kafka, Sent, wait_until
from py_common.contracts import Anomaly

GROUP = "detector"


@dataclass(frozen=True)
class Surroundings:
    """The detector's surroundings in one test: its topics, Redpanda, Postgres, models."""

    kafka: Kafka
    database: Database
    trained: Trained
    parsed: str
    anomalies: str

    def settings(self, **changes: Any) -> Settings:
        values: dict[str, Any] = {
            "kafka_brokers": self.kafka.brokers,
            "parsed_topic": self.parsed,
            "anomalies_topic": self.anomalies,
            "group_id": GROUP,
            "start_from": "earliest",
            "traces_dir": self.trained.traces,
            "windows_dir": self.trained.windows,
            "database_url": self.database.url,
            "host": "127.0.0.1",
            "metrics_port": 0,  # any free port: the stack's detector may be using 8130
            "batch_wait_ms": 100,
        }
        return Settings(**{**values, **changes})

    def send(self, lines: Sequence[Line]) -> None:
        """logs.parsed messages, keyed by service as log-ingestor sends them."""
        producer = Producer({"bootstrap.servers": self.kafka.brokers})
        for one in lines:
            producer.produce(self.parsed, value=event_json(one), key=one.service.encode())
        assert producer.flush(30) == 0

    def run_until(self, done: Callable[[], bool]) -> None:
        """Runs the detector until `done`, every line is marked as read and every anomaly
        as sent, then stops it."""
        with RunningDetector(self.settings()) as detector:
            wait_until(
                lambda: (
                    not detector.running or (done() and self.unread() == 0 and self.unsent() == 0)
                )
            )
        assert detector.error is None

    def run_until_clock(self, watermark: datetime | None) -> None:
        """Runs the detector until its clock is at `watermark`, then stops it."""
        assert watermark is not None
        metrics.WATERMARK.set(0)  # not a previous run's
        self.run_until(
            lambda: (
                REGISTRY.get_sample_value("detector_watermark_timestamp_seconds")
                == watermark.timestamp()
            )
        )

    def unread(self) -> int:
        return self.kafka.unread(GROUP, self.parsed)

    def scores(self) -> list[dict[str, Any]]:
        return self.database.rows("SELECT * FROM detector.window_scores")

    def stored(self) -> list[dict[str, Any]]:
        return self.database.rows("SELECT * FROM detector.anomalies")

    def sent(self) -> list[Sent]:
        return self.kafka.read_all(self.anomalies)

    def unsent(self) -> int:
        sql = "SELECT count(*) FROM detector.anomalies WHERE published_at IS NULL"
        return int(self.database.scalar(sql))


@pytest.fixture
def surroundings(kafka: Kafka, database: Database, trained: Trained) -> Surroundings:
    suffix = uuid.uuid4().hex[:8]
    surroundings = Surroundings(
        kafka, database, trained, f"logs.parsed.{suffix}", f"anomalies.{suffix}"
    )
    kafka.create_topics(surroundings.parsed)
    kafka.create_topics(surroundings.anomalies, partitions=1)
    return surroundings


@dataclass(frozen=True)
class Verdicts:
    scores: list[WindowScore]
    found: list[Anomaly]
    watermark: datetime | None  # where the core's clock ended


def core(trained: Trained, lines: Sequence[Line]) -> Verdicts:
    """What the core makes of the lines, read in time order from one source."""
    detector = Detector(Models.load(trained.traces, trained.windows))
    found = [finding for one in lines for finding in detector.add(one)]
    scores = [f for f in found if isinstance(f, WindowScore)]
    anomalies = [a for f in found if (a := anomaly_of(f, SEEN)) is not None]
    return Verdicts(scores, anomalies, detector.watermark)


def without_detected_at(anomaly: Anomaly | dict[str, Any]) -> dict[str, Any]:
    values = anomaly if isinstance(anomaly, dict) else anomaly.model_dump(mode="json")
    return {name: value for name, value in values.items() if name != "detected_at"}


def test_it_finds_what_the_core_finds_in_the_same_lines(surroundings: Surroundings) -> None:
    rows = shop_rows(T0, 9, seed=3, broken=[3], silent_payments=[5], slow=[6], new_route=[7])
    lines = lines_of(rows)
    expected = core(surroundings.trained, lines)
    assert {a.kind for a in expected.found} == {"window", "trace"}  # the faults are found
    surroundings.send(lines)

    surroundings.run_until_clock(expected.watermark)

    assert {
        (r["start_at"], r["service"], r["score"], r["alert"]) for r in surroundings.scores()
    } == {(s.start, s.service, s.score, s.alert) for s in expected.scores}
    stored = {row["anomaly_id"]: row for row in surroundings.stored()}
    assert set(stored) == {a.anomaly_id for a in expected.found}
    sent = surroundings.sent()
    assert Counter(s.value["anomaly_id"] for s in sent) == Counter(set(stored))  # once each
    by_id = {a.anomaly_id: a for a in expected.found}
    for message in sent:
        assert errors("anomalies", message.value) == []
        assert undeclared_fields("anomalies", message.value) == set()
        assert message.key == message.value["services"][0].encode()
        assert without_detected_at(message.value) == without_detected_at(
            by_id[message.value["anomaly_id"]]
        )
    assert all(row["published_at"] is not None for row in stored.values())
    # The lines really were spread: at least two partitions had some.
    assert len({s.partition for s in surroundings.kafka.read_all(surroundings.parsed)}) >= 2


def test_lines_that_come_while_it_runs_give_the_same_verdicts(
    surroundings: Surroundings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As log-ingestor sends them: a few seconds of lines at a time, so the partitions are
    # read to their end again and again, and a caught-up one gets new lines.
    lines = lines_of(shop_rows(T0, 7, seed=5, broken=[3], silent_payments=[4]))
    expected = core(surroundings.trained, lines)
    bursts: dict[int, list[Line]] = {}
    for one in lines:
        bursts.setdefault(int((one.time - T0).total_seconds()) // 3, []).append(one)
    metrics.WATERMARK.set(0)
    caught_up: Counter[str] = Counter()
    original = Detector.caught_up

    def counted(detector: Detector, source: str) -> list[Finding]:
        caught_up[source] += 1
        return original(detector, source)

    monkeypatch.setattr(Detector, "caught_up", counted)

    assert expected.watermark is not None
    end = expected.watermark.timestamp()

    with RunningDetector(surroundings.settings()) as detector:
        for burst in bursts.values():
            surroundings.send(burst)
            time.sleep(0.02)
        wait_until(
            lambda: (
                not detector.running
                or REGISTRY.get_sample_value("detector_watermark_timestamp_seconds") == end
            )
        )
        wait_until(lambda: not detector.running or surroundings.unsent() == 0)
    assert detector.error is None

    assert {(r["start_at"], r["service"], r["score"]) for r in surroundings.scores()} == {
        (s.start, s.service, s.score) for s in expected.scores
    }
    stored = {row["anomaly_id"] for row in surroundings.stored()}
    assert stored == {a.anomaly_id for a in expected.found}
    # The partitions with lines were read to their end, then got more, again and again.
    assert sum(n > 10 for n in caught_up.values()) >= 2, caught_up


def test_a_restart_reads_on_from_where_it_stopped(surroundings: Surroundings) -> None:
    lines = lines_of(shop_rows(T0, 12, seed=4, broken=[3, 9]))
    cut = T0 + 6 * MINUTE
    before, after = [x for x in lines if x.time < cut], [x for x in lines if x.time >= cut]
    first = core(surroundings.trained, before)
    surroundings.send(before)
    surroundings.run_until_clock(first.watermark)

    # Started again on lines it has not read: its first minute is a warm-up again.
    second = core(surroundings.trained, after)
    surroundings.send(after)
    surroundings.run_until_clock(second.watermark)

    starts = {row["start_at"] for row in surroundings.scores()}
    assert starts == {s.start for s in first.scores} | {s.start for s in second.scores}
    # The minute still open when it stopped, and the warm-up after the restart.
    assert starts.isdisjoint({cut - MINUTE, cut})
    stored = {row["anomaly_id"] for row in surroundings.stored()}
    assert stored == {a.anomaly_id for a in first.found + second.found}
    assert sorted(s.value["anomaly_id"] for s in surroundings.sent()) == sorted(stored)


def test_anomalies_a_crash_left_unsent_are_sent_at_the_next_start(
    surroundings: Surroundings,
) -> None:
    left = [a for f in (window_score(), trace_anomaly()) if (a := anomaly_of(f, SEEN))]
    store = Store(surroundings.database.url)
    try:
        store.save([window_score()], left, SEEN)
    finally:
        store.close()
    assert surroundings.unsent() == 2

    surroundings.run_until(lambda: True)  # until nothing is left unsent

    sent = surroundings.sent()
    assert sorted(s.value["anomaly_id"] for s in sent) == sorted(a.anomaly_id for a in left)
    assert {s.key for s in sent} == {b"shop-orders", b"shop-storefront"}


@pytest.mark.parametrize("topic", ["parsed_topic", "anomalies_topic"])
def test_it_stops_at_once_if_a_topic_is_missing(surroundings: Surroundings, topic: str) -> None:
    settings = surroundings.settings(**{topic: "no.such.topic"})

    with pytest.raises(TopicError, match=r"topic no\.such\.topic"):
        serve(settings, threading.Event())
