"""The ingestor's loop: read a batch from logs.raw, store it, pass it on to logs.parsed,
then mark it as read.

The order is what makes a crash harmless. A batch is marked as read (its offsets
committed) only after it is stored and logs.parsed has confirmed every event. A crash
before that point means the batch is read again: the database skips events it already
has, and logs.parsed may get some events twice (each carries its event ID). Nothing is
lost. On any error the process stops, and Compose or Kubernetes starts it again.
"""

import logging
import signal
import threading
import time
from collections.abc import Callable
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

from log_ingestor import metrics
from log_ingestor.config import SERVICE, Settings
from log_ingestor.ingest import Ingestor
from log_ingestor.store import Store
from log_ingestor.templates import Templates
from py_common.logs import get_logger

logger = get_logger()

LAG_EVERY_S = 5.0  # how often the consumer lag metric is refreshed
FLUSH_TIMEOUT_S = 30.0  # how long logs.parsed may take to confirm a batch

# What signal.signal takes and returns.
Handler = Callable[[int, FrameType | None], Any] | int | signal.Handlers | None


class PublishError(RuntimeError):
    """logs.parsed did not confirm every event of a batch."""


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
        key: bytes,
        on_delivery: Callable[[KafkaError | None, Message], None],
    ) -> None: ...
    def poll(self, timeout: float) -> int: ...
    def flush(self, timeout: float) -> int: ...


def run(settings: Settings) -> None:
    """Runs until SIGTERM or Ctrl+C. Raises on any error (the caller logs it and exits)."""
    logger.info(
        "ingestor starting",
        brokers=settings.kafka_brokers,
        topic=settings.raw_topic,
        database=settings.database_for_logs,
        metrics_port=settings.metrics_port,
    )
    stop = threading.Event()
    previous = _stop_on_signals(stop)
    server, _ = start_http_server(settings.metrics_port, addr=settings.host)
    store = Store(settings.database_url)
    try:
        with store.writer_lock(on_wait=lambda: logger.warning("waiting for the writer lock")):
            templates = Templates(store.load_parser_state())
            ingestor = Ingestor(store, templates)
            consumer = Consumer(_consumer_config(settings))
            producer = Producer(_producer_config(settings))
            consumer.subscribe([settings.raw_topic])
            logger.info("ingestor started", templates=len(templates.texts()))
            try:
                loop(settings, ingestor, consumer, producer, stop, partial(_update_lag, consumer))
            finally:
                consumer.close()  # leaves the group at once, so a restart need not wait
                producer.flush(FLUSH_TIMEOUT_S)
            logger.info("ingestor stopped")
    finally:
        store.close()
        server.shutdown()
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def loop(
    settings: Settings,
    ingestor: Ingestor,
    consumer: Reader,
    producer: Writer,
    stop: threading.Event,
    lag: Callable[[], None] = lambda: None,
) -> None:
    """Batch after batch, until `stop` is set."""
    failures: list[KafkaError] = []

    def delivered(error: KafkaError | None, _: Message) -> None:
        if error is not None:
            failures.append(error)

    lag_at = 0.0
    while not stop.is_set():
        messages = consumer.consume(settings.batch_messages, settings.batch_wait_ms / 1_000)
        payloads = _payloads(messages)
        if payloads:
            started = time.perf_counter()
            result = ingestor.process(payloads)
            for parsed in result.parsed:
                _produce(producer, settings.parsed_topic, parsed.key, parsed.to_json(), delivered)
            waiting = producer.flush(FLUSH_TIMEOUT_S)
            if failures:
                raise PublishError(
                    f"{len(failures)} events refused by {settings.parsed_topic}, "
                    f"the first with: {failures[0]}"
                )
            if waiting:
                raise PublishError(
                    f"{waiting} events not confirmed by {settings.parsed_topic} "
                    f"within {FLUSH_TIMEOUT_S:.0f} s"
                )
            consumer.commit(asynchronous=False)
            metrics.BATCH_SECONDS.observe(time.perf_counter() - started)
        if time.monotonic() - lag_at >= LAG_EVERY_S:
            lag()
            lag_at = time.monotonic()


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
    key: bytes,
    value: bytes,
    delivered: Callable[[KafkaError | None, Message], None],
) -> None:
    while True:
        try:
            producer.produce(topic, value=value, key=key, on_delivery=delivered)
            return
        except BufferError:  # the producer's local queue is full: let it send some
            producer.poll(1.0)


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
