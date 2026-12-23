"""The ingestor's loop: read a batch from logs.raw, store it, pass it on to logs.parsed,
then mark it as read.

The order is what makes a crash harmless. A batch is marked as read (its offsets
committed) only after it is stored and logs.parsed has confirmed every event. A crash
before that point means the batch is read again: the database skips events it already
has, and logs.parsed may get some events twice (each carries its event ID). Nothing is
lost. On any error the process stops, and Compose or Kubernetes starts it again.

After each batch's lines, every partition of logs.parsed gets a progress marker (ADR
0039): the time of the latest line read so far. Kafka keeps a partition's order, so a
reader that reaches the marker has that partition's lines up to then, even a partition
whose services wrote nothing (py_common.progress).

Between two batches the loop does its chores: refreshing the lag metric every few seconds,
and dropping days older than the retention every hour (retention.py).
"""

import logging
import signal
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import partial
from types import FrameType
from typing import Any, Literal, Protocol

from confluent_kafka import (
    Consumer,
    KafkaError,
    KafkaException,
    Message,
    Producer,
    TopicPartition,
)
from prometheus_client import start_http_server

from log_ingestor import metrics, retention
from log_ingestor.config import SERVICE, Settings
from log_ingestor.ingest import Ingestor
from log_ingestor.store import Store
from log_ingestor.templates import Templates
from py_common import progress
from py_common.contracts import IngestProgress
from py_common.logs import get_logger

logger = get_logger()

LAG_EVERY_S = 5.0  # how often the consumer lag metric is refreshed
RETENTION_EVERY_S = 3_600.0  # how often days older than the retention are dropped
FLUSH_TIMEOUT_S = 30.0  # how long logs.parsed may take to confirm a batch
TOPICS_TIMEOUT_S = 10.0  # how long Kafka may take to say which partitions a topic has

# What signal.signal takes and returns.
Handler = Callable[[int, FrameType | None], Any] | int | signal.Handlers | None


class PublishError(RuntimeError):
    """logs.parsed did not confirm every message of a batch (lines and markers)."""


class TopicError(RuntimeError):
    """logs.parsed does not exist, or Kafka could not say which partitions it has."""


class Every:
    """A chore: runs `action` on the first call, then on calls at least `seconds` apart."""

    def __init__(
        self,
        seconds: float,
        action: Callable[[], object],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._seconds = seconds
        self._action = action
        self._clock = clock
        self._last: float | None = None

    def __call__(self) -> None:
        now = self._clock()
        if self._last is None or now - self._last >= self._seconds:
            self._action()
            self._last = now


class Reader(Protocol):
    """The part of a Kafka consumer the loop uses."""

    def consume(self, num_messages: int, timeout: float) -> list[Message]: ...
    def commit(self, *, asynchronous: Literal[False]) -> list[TopicPartition]: ...


class Writer(Protocol):
    """The part of a Kafka producer the loop uses."""

    def produce(
        self,
        topic: str,
        *,
        value: bytes,
        key: bytes | None = ...,
        partition: int = ...,
        headers: progress.Headers | None = ...,
        on_delivery: Callable[[KafkaError | None, Message], None],
    ) -> None: ...
    def poll(self, timeout: float) -> int: ...
    def flush(self, timeout: float) -> int: ...


def run(settings: Settings) -> None:
    """Runs until SIGTERM or Ctrl+C. Raises on any error (the caller logs it and exits)."""
    stop = threading.Event()
    previous = _stop_on_signals(stop)
    try:
        serve(settings, stop)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def serve(settings: Settings, stop: threading.Event) -> None:
    """Runs until `stop` is set. Raises on any error. Unlike run(), it works in any thread
    (Python sets signal handlers only in the main one): the integration tests run it in
    one, then set `stop`."""
    logger.info(
        "ingestor starting",
        brokers=settings.kafka_brokers,
        topic=settings.raw_topic,
        database=settings.database_for_logs,
        metrics_port=settings.metrics_port,
        retention_days=settings.retention_days,
    )
    server, _ = start_http_server(settings.metrics_port, addr=settings.host)
    store = Store(settings.database_url)
    try:
        with store.writer_lock(on_wait=lambda: logger.warning("waiting for the writer lock")):
            recounted = store.check_counts()  # before any line is stored (ADR 0077)
            if recounted is not None:
                lines, before = recounted
                logger.info("stored lines counted again", lines=lines, counted_before=before)
            templates = Templates(store.load_parser_state())
            ingestor = Ingestor(store, templates)
            producer = Producer(_producer_config(settings))
            partitions = _partitions(producer, settings.parsed_topic)  # before any reading
            consumer = Consumer(_consumer_config(settings))
            consumer.subscribe([settings.raw_topic])
            logger.info(
                "ingestor started", templates=len(templates.texts()), partitions=len(partitions)
            )
            chores = [
                Every(LAG_EVERY_S, partial(_update_lag, consumer)),
                Every(
                    RETENTION_EVERY_S,
                    lambda: retention.drop_old_days(
                        store, settings.retention_days, datetime.now(UTC)
                    ),
                ),
            ]
            try:
                loop(settings, ingestor, consumer, producer, stop, chores, partitions)
            finally:
                consumer.close()  # leaves the group at once, so a restart need not wait
                producer.flush(FLUSH_TIMEOUT_S)
            logger.info("ingestor stopped")
    finally:
        store.close()
        server.shutdown()


def loop(
    settings: Settings,
    ingestor: Ingestor,
    consumer: Reader,
    producer: Writer,
    stop: threading.Event,
    chores: Sequence[Callable[[], None]] = (),
    partitions: Sequence[int] = (0,),
) -> None:
    """Batch after batch, until `stop` is set. After each poll, even one that brought
    nothing, the chores run (each one knows itself whether it is due). `partitions` are
    logs.parsed's, which each get a progress marker after every batch."""
    failures: list[KafkaError] = []
    latest: datetime | None = None  # the latest line time read since the start

    def delivered(error: KafkaError | None, _: Message) -> None:
        if error is not None:
            failures.append(error)

    while not stop.is_set():
        messages = consumer.consume(settings.batch_messages, settings.batch_wait_ms / 1_000)
        payloads = _payloads(messages)
        if payloads:
            started = time.perf_counter()
            result = ingestor.process(payloads)
            for parsed in result.parsed:
                _produce(producer, settings.parsed_topic, parsed.to_json(), delivered,
                         key=parsed.key)  # fmt: skip
                if latest is None or parsed.event.time > latest:  # it never goes back
                    latest = parsed.event.time
            if latest is not None:  # after the lines, so behind them in every partition
                marker = IngestProgress(latest=latest).model_dump_json().encode()
                for partition in partitions:
                    _produce(producer, settings.parsed_topic, marker, delivered,
                             partition=partition, headers=progress.HEADERS)  # fmt: skip
            waiting = producer.flush(FLUSH_TIMEOUT_S)
            if failures:
                raise PublishError(
                    f"{len(failures)} messages refused by {settings.parsed_topic}, "
                    f"the first with: {failures[0]}"
                )
            if waiting:
                raise PublishError(
                    f"{waiting} messages not confirmed by {settings.parsed_topic} "
                    f"within {FLUSH_TIMEOUT_S:.0f} s"
                )
            consumer.commit(asynchronous=False)
            metrics.BATCH_SECONDS.observe(time.perf_counter() - started)
        for chore in chores:
            chore()


def _payloads(messages: list[Message]) -> list[bytes]:
    payloads = []
    for message in messages:
        error = message.error()
        if error is not None:
            if error.fatal():
                raise KafkaException(error)
            logger.warning("kafka error", err=str(error))  # librdkafka retries by itself
            continue
        value = message.value()
        if value is not None:
            payloads.append(value)
    return payloads


def _produce(
    producer: Writer,
    topic: str,
    value: bytes,
    delivered: Callable[[KafkaError | None, Message], None],
    *,
    key: bytes | None = None,
    partition: int = -1,  # -1: chosen from the key
    headers: progress.Headers | None = None,
) -> None:
    while True:
        try:
            producer.produce(topic, value=value, key=key, partition=partition,
                             headers=headers, on_delivery=delivered)  # fmt: skip
            return
        except BufferError:  # the producer's local queue is full: let it send some
            producer.poll(1.0)


def _partitions(producer: Producer, topic: str) -> list[int]:
    """logs.parsed's partitions, asked once at start; TopicError if it does not exist
    (topics are made only by deploy/redpanda/create-topics.sh, ADR 0023, so a partition
    added later needs a restart, as in the detector)."""
    found = producer.list_topics(topic, timeout=TOPICS_TIMEOUT_S).topics.get(topic)
    if found is None or found.error is not None or not found.partitions:
        problem = "missing" if found is None or found.error is None else found.error.str()
        raise TopicError(f"topic {topic}: {problem}")
    return sorted(found.partitions)


def _update_lag(consumer: Consumer) -> None:
    """Per partition: messages in logs.raw after the last one marked as read."""
    assignment = consumer.assignment()
    if not assignment:
        return
    try:
        for partition in consumer.committed(assignment, timeout=1.0):
            low, high = consumer.get_watermark_offsets(partition, timeout=1.0)
            read_up_to = partition.offset if partition.offset >= 0 else low  # nothing yet
            metrics.CONSUMER_LAG.labels(partition=str(partition.partition)).set(
                max(high - read_up_to, 0)
            )
    except KafkaException as exc:  # a metric is not worth stopping for
        logger.warning("consumer lag not updated", err=exc)


def _consumer_config(settings: Settings) -> dict[str, object]:
    return {
        "bootstrap.servers": settings.kafka_brokers,
        "group.id": settings.group_id,
        "client.id": SERVICE,
        # Marked as read only once stored and passed on (see the top of this file).
        "enable.auto.commit": False,
        # A new group starts with the oldest line Redpanda still keeps (24 h, ADR 0023).
        "auto.offset.reset": "earliest",
        "error_cb": _kafka_error,
        "logger": _librdkafka_logger(),
    }


def _producer_config(settings: Settings) -> dict[str, object]:
    return {
        "bootstrap.servers": settings.kafka_brokers,
        "client.id": SERVICE,
        # Retries never repeat or reorder an event within a partition.
        "enable.idempotence": True,
        "compression.type": "zstd",
        "linger.ms": 20,  # a few ms to fill a batch; the whole batch is flushed anyway
        # Topics are made only by create-topics.sh (ADR 0023). Without this, asking
        # for a missing topic's partitions would create it on a broker that allows it.
        "allow.auto.create.topics": False,
        "error_cb": _kafka_error,
        "logger": _librdkafka_logger(),
    }


def _kafka_error(error: KafkaError) -> None:
    """Errors of the connection as a whole, such as every broker being down."""
    if error.fatal():
        raise KafkaException(error)
    logger.warning("kafka error", err=str(error))  # librdkafka reconnects by itself


def _librdkafka_logger() -> logging.Logger:
    # librdkafka's own lines put values inside the text (ADR 0014): warnings only.
    librdkafka = logging.getLogger("librdkafka")
    librdkafka.setLevel(logging.WARNING)
    return librdkafka


def _stop_on_signals(stop: threading.Event) -> dict[signal.Signals, Handler]:
    """Sets `stop` on SIGTERM (how Compose and Kubernetes stop a container) and on
    Ctrl+C. Returns the handlers it replaced."""

    def handle(signum: int, _: FrameType | None) -> None:
        logger.info("ingestor stopping", signal=signal.Signals(signum).name)
        stop.set()

    return {signum: signal.signal(signum, handle) for signum in (signal.SIGTERM, signal.SIGINT)}
