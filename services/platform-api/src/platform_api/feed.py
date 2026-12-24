"""The live feed's Kafka side (ADR 0056): one reader per API process, from the newest
message of three topics, each message read by its contract and made into the frame the
dashboards get.

| Topic         | Message                        | Frame                  | Channel     |
| ------------- | ------------------------------ | ---------------------- | ----------- |
| `logs.parsed` | a log line (`ParsedLogEvent`)  | `{"type": "log"}`      | `logs`      |
| `logs.parsed` | a progress marker              | none: not for people   |             |
| `anomalies`   | an anomaly (`Anomaly`)         | `{"type": "anomaly"}`  | `anomalies` |
| `anomalies`   | the detector's progress marker | `{"type": "judged"}`   | `anomalies` |
| `events.live` | an incident event              | `{"type": "incident"}` | `incidents` |

Each frame is `{"type": ..., "data": <the message as its contract says>}`, made into
text once and sent as it is to every dashboard that wants it. A message that breaks its
contract is skipped, with a warning; so is a kind this API does not know yet (a Kafka
`kind` header other than progress, ADR 0055).

The reader assigns itself every partition by hand, at the newest offset, and never
commits: each API process sees everything, and from the moment it started. History is
for the REST routes. Without Redpanda, or before the topics exist, it waits and tries
again; the rest of the API works meanwhile.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from confluent_kafka import Consumer, KafkaError, KafkaException, TopicPartition
from pydantic import BaseModel, ValidationError

from platform_api.config import SERVICE
from platform_api.metrics import LIVE_MESSAGES
from py_common import progress
from py_common.contracts import Anomaly, DetectorProgress, IncidentEvent, ParsedLogEvent
from py_common.logs import get_logger

logger = get_logger()

Channel = Literal["logs", "anomalies", "incidents"]
CHANNELS: tuple[Channel, ...] = ("logs", "anomalies", "incidents")
for _channel in CHANNELS:  # there from the start, at 0, or the first would be no increase
    LIVE_MESSAGES.labels(_channel, "broken")
Headers = list[tuple[str, progress.Value]]

RETRY_S = 10.0  # between tries to reach Redpanda and find the topics
POLL_S = 0.25  # the longest a read waits, so that stop() is noticed soon
LIST_S = 2.0  # the longest one try to list the topics waits (and so stop())


@dataclass(frozen=True)
class Item:
    """One frame for the dashboards, with what their filters look at."""

    channel: Channel
    text: str  # the frame, as sent
    services: tuple[str, ...] = ()
    severity: str | None = None
    trace_id: str | None = None
    kind: str | None = None  # an anomaly's: window or trace


def frame(kind: str, data: BaseModel) -> str:
    return f'{{"type":"{kind}","data":{data.model_dump_json()}}}'


def read(channel: Channel, value: bytes | None, headers: Headers | None) -> Item | None:
    """The frame for one message of the channel's topic; None for one not for people,
    one of a kind not known here, or one that breaks its contract. Each is counted
    (metrics.LIVE_MESSAGES)."""
    try:
        item = _framed(channel, value, headers)
    except ValidationError as exc:
        LIVE_MESSAGES.labels(channel, "broken").inc()
        logger.warning(
            "live message skipped: breaks its contract",
            channel=channel,
            err=exc.errors(include_url=False, include_input=False)[0]["msg"],
        )
        return None
    LIVE_MESSAGES.labels(channel, "skipped" if item is None else "framed").inc()
    return item


def _framed(channel: Channel, value: bytes | None, headers: Headers | None) -> Item | None:
    pairs = list(headers or [])
    marker = progress.is_progress(pairs)
    if not marker and any(key == progress.KIND for key, _ in pairs):
        return None  # a later kind of message (ADR 0055): not known here yet
    if channel == "logs":
        if marker:
            return None
        line = ParsedLogEvent.model_validate_json(value or b"", strict=True)
        return Item(
            "logs",
            frame("log", line),
            services=(line.service,),
            severity=line.severity,
            trace_id=line.trace_id,
        )
    if channel == "anomalies":
        if marker:
            judged = DetectorProgress.model_validate_json(value or b"", strict=True)
            return Item("anomalies", frame("judged", judged))
        anomaly = Anomaly.model_validate_json(value or b"", strict=True)
        return Item(
            "anomalies",
            frame("anomaly", anomaly),
            services=tuple(anomaly.services),
            trace_id=anomaly.trace_id,
            kind=anomaly.kind,
        )
    if marker:
        return None
    event = IncidentEvent.model_validate_json(value or b"", strict=True)
    return Item("incidents", frame("incident", event), services=tuple(event.incident.services))


class Feed(Protocol):
    """Where the live items come from: Kafka, or a fake in tests."""

    def start(self, deliver: Callable[[Item], None]) -> None: ...
    def stop(self) -> None: ...
    def reading(self) -> bool:
        """Whether it reads its topics now (/readyz shows it)."""
        ...


class KafkaFeed:
    """Reads the topics in a thread of its own, from their newest offsets, and gives each
    item to `deliver` (from that thread)."""

    def __init__(self, brokers: str, topics: Mapping[Channel, str], retry_s: float = RETRY_S):
        self._brokers = brokers
        self._channels = {topic: channel for channel, topic in topics.items()}
        self._retry_s = retry_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.ready = threading.Event()  # set once it reads every topic

    def start(self, deliver: Callable[[Item], None]) -> None:
        self._thread = threading.Thread(
            target=self._run, args=(deliver,), name="live-feed", daemon=True
        )
        self._thread.start()

    def reading(self) -> bool:
        return self.ready.is_set() and not self._stop.is_set()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def _run(self, deliver: Callable[[Item], None]) -> None:
        consumer = Consumer(self._config())
        try:
            if not self._assign(consumer):
                return
            self.ready.set()
            logger.info("live feed reading", topics=sorted(self._channels))
            while not self._stop.is_set():
                for message in consumer.consume(500, POLL_S):
                    error = message.error()
                    if error is not None:
                        logger.warning("live feed kafka error", err=str(error))
                        continue
                    channel = self._channels.get(message.topic() or "")
                    if channel is None:
                        continue
                    item = read(channel, message.value(), _headers(message.headers()))
                    if item is not None:
                        deliver(item)
        except Exception:
            # The feed is not worth the API: the REST routes go on. Dashboards get nothing
            # new until a restart, and the log says why.
            logger.exception("live feed stopped")
        finally:
            consumer.close()

    def _assign(self, consumer: Consumer) -> bool:
        """Every partition of every topic, at its newest offset. Waits for Redpanda and for
        missing topics; False if asked to stop meanwhile."""
        while not self._stop.is_set():
            try:
                found = consumer.list_topics(timeout=LIST_S).topics
                missing = sorted(
                    topic
                    for topic in self._channels
                    if topic not in found or found[topic].error is not None
                )
                if not missing:
                    # Each partition's newest offset, read now rather than left to the first
                    # fetch (OFFSET_END): what comes after `ready` is read, whatever the timing.
                    assignment = []
                    for topic in self._channels:
                        for partition in found[topic].partitions:
                            start = TopicPartition(topic, int(partition))
                            _, newest = consumer.get_watermark_offsets(start, timeout=5)
                            assignment.append(TopicPartition(topic, int(partition), newest))
                    consumer.assign(assignment)
                    return True
                logger.warning("live feed waiting for its topics", missing=missing)
            except KafkaException as exc:
                logger.warning("live feed waiting for kafka", err=str(exc))
            self._stop.wait(self._retry_s)
        return False

    def _config(self) -> dict[str, object]:
        return {
            "bootstrap.servers": self._brokers,
            # Needed by the client, never used: partitions are assigned by hand and
            # nothing is committed, so every API process reads everything.
            "group.id": f"{SERVICE}-live",
            "client.id": SERVICE,
            "enable.auto.commit": False,
            "fetch.wait.max.ms": 100,  # the dashboards want it now
            "queued.max.messages.kbytes": 4_096,  # at most 4 MiB read ahead
            "error_cb": _kafka_error,
            "logger": _librdkafka_logger(),
        }


def _headers(headers: object) -> Headers:
    if isinstance(headers, dict):
        return list(headers.items())
    if isinstance(headers, list):
        return list(headers)
    return []


def _kafka_error(error: KafkaError) -> None:
    logger.warning("live feed kafka error", err=str(error))  # librdkafka reconnects by itself


def _librdkafka_logger() -> logging.Logger:
    librdkafka = logging.getLogger("librdkafka")
    librdkafka.setLevel(logging.WARNING)  # its own lines put values inside the text
    return librdkafka
