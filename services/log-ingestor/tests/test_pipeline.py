"""The whole ingestor against a real Redpanda and a real Postgres (Testcontainers): what
ADR 0026 promises, end to end. Each test gets its own topics; the database is emptied after
each one. Lines carry today's time, so retention never drops them in the middle of a test.
"""

import threading
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from prometheus_client import REGISTRY
from sqlalchemy.exc import SQLAlchemyError

from contracts_testing import errors, undeclared_fields
from ingestor_testing import (
    Database,
    Kafka,
    RunningIngestor,
    Sent,
    message,
    record,
    wait_until,
)
from log_ingestor.config import Settings
from log_ingestor.runner import TopicError, serve
from log_ingestor.store import partition_name

GROUP = "log-ingestor"
SECOND_NS = 1_000_000_000


@dataclass(frozen=True)
class Pipeline:
    """The ingestor's surroundings in one test: its topics, Redpanda and Postgres."""

    kafka: Kafka
    database: Database
    raw: str
    parsed: str

    def settings(self, group: str = GROUP) -> Settings:
        return Settings(
            kafka_brokers=self.kafka.brokers,
            raw_topic=self.raw,
            parsed_topic=self.parsed,
            group_id=group,
            database_url=self.database.url,
            host="127.0.0.1",
            metrics_port=0,  # any free port: the stack's ingestor may be using 8110
            batch_wait_ms=100,
        )

    def run_until_all_read(self, group: str = GROUP) -> None:
        """Runs the ingestor until it has marked all of logs.raw as read, then stops it."""
        with RunningIngestor(self.settings(group)) as ingestor:
            wait_until(lambda: not ingestor.running or self.kafka.unread(group, self.raw) == 0)
        assert ingestor.error is None

    def sent(self) -> list[Sent]:
        """The log lines in logs.parsed (not the progress markers)."""
        return [s for s in self.kafka.read_all(self.parsed) if not s.is_progress]

    def stored(self) -> int:
        return int(self.database.scalar("SELECT count(*) FROM log_events"))


@pytest.fixture
def pipeline(kafka: Kafka, database: Database) -> Pipeline:
    suffix = uuid.uuid4().hex[:8]
    pipeline = Pipeline(kafka, database, f"logs.raw.{suffix}", f"logs.parsed.{suffix}")
    kafka.create_topics(pipeline.raw, pipeline.parsed)
    return pipeline


def checkouts(count: int, start_ns: int) -> list[bytes]:
    """logs.raw messages of `count` checkouts, one second apart: three lines each, two in
    shop-orders and one in shop-payments. `step` numbers each service's lines in order."""
    messages = []
    for n in range(count):
        at = start_ns + n * SECOND_NS
        trace = uuid.uuid4().hex
        orders = [
            record("order created", at, trace_id=trace, order_id=n, step=2 * n),
            record("order paid", at + 5_000_000, trace_id=trace, order_id=n, step=2 * n + 1),
        ]
        payment = record("payment authorized", at + 2_000_000, trace_id=trace, step=n)
        messages += [message("shop-orders", *orders), message("shop-payments", payment)]
    return messages


def metric(name: str) -> float:
    return REGISTRY.get_sample_value(name) or 0.0


def kinds(sent: list[Sent]) -> set[tuple[Any, Any]]:
    """The pairs (message, template ID) seen."""
    return {(s.value["message"], s.value["template_id"]) for s in sent}


def test_lines_go_through_to_postgres_and_logs_parsed(pipeline: Pipeline) -> None:
    old = datetime.now(UTC).date() - timedelta(days=30)
    pipeline.database.execute(
        f"CREATE TABLE {partition_name(old)} PARTITION OF log_events"
        f" FOR VALUES FROM ('{old} 00:00+00') TO ('{old + timedelta(days=1)} 00:00+00')"
    )
    pipeline.kafka.produce(pipeline.raw, *checkouts(5, time.time_ns()))

    pipeline.run_until_all_read()

    sent = pipeline.sent()
    assert len(sent) == 15
    assert pipeline.stored() == 15
    stored_ids = {row["event_id"] for row in pipeline.database.rows("SELECT * FROM log_events")}
    assert {s.value["event_id"] for s in sent} == stored_ids
    for s in sent:
        assert errors("logs.parsed", s.value) == []
        assert undeclared_fields("logs.parsed", s.value) == set()
        assert s.key == s.value["service"].encode()
    # One service's lines stay on one partition, in the order they were written.
    by_service: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for s in sent:
        by_service[s.value["service"]].append((s.partition, int(s.value["attributes"]["step"])))
    assert set(by_service) == {"shop-orders", "shop-payments"}
    for lines in by_service.values():
        assert len({partition for partition, _ in lines}) == 1
        assert [step for _, step in lines] == list(range(len(lines)))
    assert len(kinds(sent)) == 3  # one template per kind of line
    assert partition_name(old) not in pipeline.database.partitions()  # retention, at start


def test_every_partition_ends_with_a_progress_marker_past_its_lines(
    pipeline: Pipeline,
) -> None:
    """ADR 0039, what the detector counts on: in each partition, every line is followed
    by a marker at or after its time, the markers never go back, and the partition
    ends with one. A partition no service writes to gets the markers too."""
    start = time.time_ns()
    pipeline.kafka.produce(pipeline.raw, *checkouts(4, start))
    pipeline.run_until_all_read()
    pipeline.kafka.produce(pipeline.raw, *checkouts(3, start + 10 * SECOND_NS))
    pipeline.run_until_all_read()

    by_partition: dict[int, list[Sent]] = defaultdict(list)
    for s in pipeline.kafka.read_all(pipeline.parsed):
        by_partition[s.partition].append(s)
    assert set(by_partition) == {0, 1, 2}
    latest_line = max(datetime.fromisoformat(s.value["time"]) for s in pipeline.sent())
    for messages in by_partition.values():
        assert messages[-1].is_progress
        marked = [datetime.fromisoformat(m.value["latest"]) for m in messages if m.is_progress]
        assert marked == sorted(marked)
        assert marked[-1] == latest_line
        for n, s in enumerate(messages):
            if not s.is_progress:
                after = [m for m in messages[n:] if m.is_progress]
                assert datetime.fromisoformat(after[0].value["latest"]) >= datetime.fromisoformat(
                    s.value["time"]
                )
        for m in messages:
            if m.is_progress:
                assert errors("logs.parsed.progress", m.value) == []
                assert m.key is None


def test_it_stops_at_once_if_logs_parsed_is_missing(pipeline: Pipeline) -> None:
    """It must know logs.parsed's partitions, for their progress markers."""
    settings = pipeline.settings().model_copy(update={"parsed_topic": "no.such.topic"})

    with pytest.raises(TopicError, match=r"topic no\.such\.topic"):
        serve(settings, threading.Event())


def test_a_restart_goes_on_where_the_last_run_stopped(pipeline: Pipeline) -> None:
    now = time.time_ns()
    pipeline.kafka.produce(pipeline.raw, *checkouts(3, now))
    pipeline.run_until_all_read()
    # Written while the ingestor was stopped. Only "order paid": a parser started empty
    # would number it 1, but "order created" came before it in the first run.
    later = [
        message("shop-orders", record("order paid", now + (60 + n) * SECOND_NS, order_id=n))
        for n in range(3)
    ]
    pipeline.kafka.produce(pipeline.raw, *later)

    pipeline.run_until_all_read()

    sent = pipeline.sent()
    assert Counter(Counter(s.value["event_id"] for s in sent).values()) == {1: 12}  # all, once
    assert pipeline.stored() == 12
    # The parser's stored state gave the same line the same template ID.
    assert len(kinds(sent)) == 3


def test_lines_an_older_ingestor_stored_are_counted_at_the_next_start(
    pipeline: Pipeline,
) -> None:
    now = time.time_ns()
    pipeline.kafka.produce(pipeline.raw, *checkouts(3, now))
    pipeline.run_until_all_read()
    # As an ingestor from before log_counts (ADR 0077) left them: the lines, not counted.
    pipeline.database.execute("TRUNCATE log_counts")
    pipeline.kafka.produce(pipeline.raw, *checkouts(2, now + 120 * SECOND_NS))

    pipeline.run_until_all_read()

    assert pipeline.stored() == 15
    assert pipeline.database.counts() == pipeline.database.lines_by_minute()


def test_lines_read_again_are_stored_once_and_passed_on_with_the_same_ids(
    pipeline: Pipeline,
) -> None:
    pipeline.kafka.produce(pipeline.raw, *checkouts(3, time.time_ns()))
    pipeline.run_until_all_read("first")
    stored = metric("ingestor_events_stored_total")

    # A new consumer group starts from the oldest message, so everything is read again:
    # the same as a rewind, or a crash between passing a batch on and marking it as read.
    pipeline.run_until_all_read("second")

    assert metric("ingestor_events_stored_total") == stored
    assert pipeline.stored() == 9
    assert pipeline.database.counts() == pipeline.database.lines_by_minute()  # counted once
    copies: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in pipeline.sent():
        copies[s.value["event_id"]].append(s.value)
    assert len(copies) == 9
    # Each line twice in logs.parsed, the same both times: readers drop repeats by ID.
    assert all(len(both) == 2 and both[0] == both[1] for both in copies.values())


def test_after_a_database_failure_nothing_is_lost(pipeline: Pipeline) -> None:
    pipeline.kafka.produce(pipeline.raw, *checkouts(3, time.time_ns()))
    # Storing a batch now fails, after its events were inserted in the same transaction.
    pipeline.database.execute("ALTER TABLE log_templates RENAME TO log_templates_away")
    try:
        with RunningIngestor(pipeline.settings()) as ingestor:
            wait_until(lambda: not ingestor.running)  # crash-only: it stops by itself

        assert isinstance(ingestor.error, SQLAlchemyError)
        # It stopped before passing anything on, or marking anything as read.
        assert pipeline.stored() == 0
        assert pipeline.sent() == []
        assert pipeline.kafka.unread(GROUP, pipeline.raw) == 6
    finally:
        pipeline.database.execute("ALTER TABLE log_templates_away RENAME TO log_templates")

    pipeline.run_until_all_read()  # as Compose starts it again

    assert pipeline.stored() == 9
    assert len(pipeline.sent()) == 9
