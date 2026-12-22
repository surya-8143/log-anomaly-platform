"""The live feed's Kafka side (feed.py, ADR 0056): each message read by its contract into
the frame dashboards get, or skipped; and the reader itself against a real Redpanda: from
the newest message only, waiting for Redpanda and for missing topics."""

from __future__ import annotations

import json
import socket
import time
import uuid
from dataclasses import dataclass

import pytest
from confluent_kafka import Producer

from api_testing import Logged, example, log_line
from ingestor_testing import Kafka, wait_until
from platform_api.feed import Channel, Item, KafkaFeed, read
from py_common import progress

ORDERS = "shop-orders"


def as_bytes(name: str, topic: str) -> bytes:
    return json.dumps(example(topic, name)).encode()


# ---------------------------------------------------------------- one message


def test_a_line_becomes_a_log_frame_with_what_filters_look_at() -> None:
    trace_id = "0123456789abcdef0123456789abcdef"
    item = read("logs", log_line(ORDERS, "error", trace_id=trace_id), None)

    assert item is not None
    assert (item.channel, item.services, item.severity, item.trace_id) == (
        "logs",
        (ORDERS,),
        "error",
        trace_id,
    )
    sent = json.loads(item.text)
    assert sent["type"] == "log"
    assert sent["data"]["message"] == "payment failed"


def test_an_anomaly_and_a_progress_marker_go_to_the_anomalies_channel() -> None:
    anomaly = read("anomalies", as_bytes("trace-database-error", "anomalies"), None)
    marker = read("anomalies", as_bytes("after-a-minute", "anomalies.progress"), progress.HEADERS)

    assert anomaly is not None
    assert marker is not None
    assert (anomaly.kind, anomaly.services) == ("trace", ("shop-storefront", "shop-orders"))
    assert json.loads(anomaly.text)["type"] == "anomaly"
    assert (marker.channel, marker.kind) == ("anomalies", None)
    assert json.loads(marker.text)["type"] == "judged"


def test_an_incident_event_keeps_its_contract_and_drops_unknown_fields() -> None:
    item = read("incidents", as_bytes("unknown-field-is-ignored", "events.live"), None)

    assert item is not None
    sent = json.loads(item.text)
    assert sent == {
        "type": "incident",
        "data": example("events.live", "opened-orders-database-errors"),
    }
    assert item.services == (ORDERS,)


@pytest.mark.parametrize(
    ("channel", "value", "headers"),
    [
        ("logs", b'{"latest": "2026-12-21T10:04:59.812Z"}', progress.HEADERS),  # its marker
        ("logs", log_line(), [("kind", b"sample")]),  # a kind not known here
        ("incidents", b"{}", [("kind", b"fault")]),  # a later kind (ADR 0055)
        ("incidents", b'{"judged_until": "2026-12-21T10:03:55Z"}', progress.HEADERS),
    ],
    ids=["ingest-marker", "unknown-kind", "later-kind", "marker-on-events"],
)
def test_messages_not_for_people_are_skipped_quietly(
    channel: Channel,
    value: bytes,
    headers: list[tuple[str, progress.Value]],
    logged: Logged,
) -> None:
    assert read(channel, value, headers) is None
    # Not a warning each: log-ingestor sends a marker to every partition after each batch.
    assert logged.text == ""


@pytest.mark.parametrize(
    ("channel", "value"),
    [
        ("logs", b"not json"),
        ("logs", json.dumps({**example("logs.parsed", "payment-failed"), "time": 5}).encode()),
        ("anomalies", b"{}"),
        ("incidents", json.dumps(example("events.live", "resolved", event_id=0)).encode()),
    ],
    ids=["not-json", "time-as-number", "anomaly-empty", "event-id-zero"],
)
def test_a_message_that_breaks_its_contract_is_skipped_and_logged(
    channel: Channel, value: bytes, logged: Logged
) -> None:
    assert read(channel, value, None) is None

    [line] = logged.lines()
    assert (line["msg"], line["channel"]) == ("live message skipped: breaks its contract", channel)


# ---------------------------------------------------------------- the reader


@dataclass(frozen=True)
class Topics:
    logs: str
    anomalies: str
    incidents: str

    def of(self) -> dict[Channel, str]:
        return {"logs": self.logs, "anomalies": self.anomalies, "incidents": self.incidents}


@pytest.fixture
def topics(kafka: Kafka) -> Topics:
    name = uuid.uuid4().hex[:8]
    found = Topics(f"logs.parsed.{name}", f"anomalies.{name}", f"events.live.{name}")
    kafka.create_topics(found.logs)  # three partitions, as create-topics.sh makes it
    kafka.create_topics(found.anomalies, found.incidents, partitions=1)
    return found


def produce(
    kafka: Kafka, topic: str, value: bytes, headers: list[tuple[str, progress.Value]] | None = None
) -> None:
    producer = Producer({"bootstrap.servers": kafka.brokers})
    producer.produce(topic, value=value, headers=headers)
    assert producer.flush(30) == 0


def test_it_reads_every_topic_from_the_newest_message(kafka: Kafka, topics: Topics) -> None:
    produce(kafka, topics.logs, log_line(message="before the API started"))
    received: list[Item] = []
    feed = KafkaFeed(kafka.brokers, topics.of(), retry_s=0.2)
    feed.start(received.append)
    try:
        assert feed.ready.wait(30)
        produce(kafka, topics.logs, log_line(message="after"))
        produce(kafka, topics.anomalies, as_bytes("window-database-errors", "anomalies"))
        produce(
            kafka,
            topics.anomalies,
            as_bytes("after-a-minute", "anomalies.progress"),
            progress.HEADERS,
        )
        produce(kafka, topics.incidents, as_bytes("resolved", "events.live"))
        wait_until(lambda: len(received) >= 4, timeout_s=30)
    finally:
        feed.stop()

    kinds = sorted(json.loads(item.text)["type"] for item in received)
    assert kinds == ["anomaly", "incident", "judged", "log"]
    [line] = [json.loads(item.text) for item in received if item.channel == "logs"]
    assert line["data"]["message"] == "after"


def test_it_waits_for_a_missing_topic(kafka: Kafka) -> None:
    name = uuid.uuid4().hex[:8]
    topics = Topics(f"logs.parsed.{name}", f"anomalies.{name}", f"events.live.{name}")
    kafka.create_topics(topics.logs, topics.anomalies, partitions=1)
    feed = KafkaFeed(kafka.brokers, topics.of(), retry_s=0.2)
    feed.start(lambda _: None)
    try:
        assert not feed.ready.wait(1.5)  # events.live is missing
        assert not feed.reading()  # /readyz: "waiting"
        kafka.create_topics(topics.incidents, partitions=1)
        assert feed.ready.wait(30)
        assert feed.reading()
    finally:
        feed.stop()

    assert not feed.reading()


def a_closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_without_kafka_it_waits_and_stops_when_asked() -> None:
    feed = KafkaFeed(f"127.0.0.1:{a_closed_port()}", {"logs": "logs.parsed"}, retry_s=0.2)
    feed.start(lambda _: None)
    assert not feed.ready.wait(1.0)
    assert not feed.reading()

    started = time.monotonic()
    feed.stop()

    assert time.monotonic() - started < 5  # at most one 2 s try to list the topics
