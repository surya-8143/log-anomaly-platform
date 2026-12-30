"""The correlator's loop (ADR 0041): read the anomalies topic, correlate, store, mark as read.

- **One correlator reads the topic's one partition** (assigned by hand). It holds a lock
  in platform-db, so a second copy waits until the first stops. The topic must have
  exactly one partition: only then does every anomaly a progress marker covers come
  before that marker (ADR 0040). It asks Redpanda itself where to read on, until it gets
  an answer (ADR 0109).
- **At start** it loads the open incident a previous run left, if any.
- **Per batch:** anomalies whose ID was taken before are dropped as repeats (the topic
  delivers at least once); the rest and the progress markers go to the core
  (correlate.py) in the topic's order; its changes are stored in one transaction; then
  the batch is marked as read. A crash in between repeats the batch, whose anomalies are
  then repeats, so nothing is counted twice.
- **A message that breaks its contract** (an anomaly's or a progress marker's) is counted
  and skipped.
- **Discord** (ADR 0042): with `DISCORD_WEBHOOK_URL` set, the notifier (notify.py) runs
  as a chore after every poll and sends the stored events from the outbox.
- **events.live** (ADR 0055): the publisher (live.py), a chore too, sends the stored
  events to the topic the API forwards to the dashboards. The topic must exist.
- **On any database or Kafka error it stops** (crash-only); Compose starts it again.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Callable, Collection, Sequence
from datetime import datetime, timedelta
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
from pydantic import ValidationError

from correlator import metrics
from correlator.config import SERVICE, Settings
from correlator.correlate import Changes, Correlator
from correlator.discord import Webhook
from correlator.live import Publisher
from correlator.notify import Notifier
from correlator.store import Store
from py_common import progress
from py_common.contracts import Anomaly, DetectorProgress
from py_common.logs import get_logger

logger = get_logger()

LAG_EVERY_S = 5.0  # how often the consumer lag metric is refreshed
# Asking where to read on, at the start (places()):
ASK_TIMEOUT_S = 5.0
ASK_AGAIN_S = 0.5
READY_WITHIN_S = 30.0

# What signal.signal takes and returns.
Handler = Callable[[int, FrameType | None], Any] | int | signal.Handlers | None


class TopicError(RuntimeError):
    """The anomalies topic is missing or has more than one partition, or events.live is
    missing."""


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


class Positions(Protocol):
    """The part of a Kafka consumer that says where to read on."""

    def committed(
        self, partitions: list[TopicPartition], timeout: float
    ) -> list[TopicPartition]: ...
    def get_watermark_offsets(
        self, partition: TopicPartition, timeout: float
    ) -> tuple[int, int]: ...


class Reader(Protocol):
    """The part of a Kafka consumer the loop uses."""

    def consume(self, num_messages: int, timeout: float) -> list[Message]: ...
    def commit(self, *, asynchronous: Literal[False]) -> list[TopicPartition]: ...


class Incidents(Protocol):
    """The part of the store the loop uses (store.py)."""

    def known(self, anomaly_ids: Collection[str]) -> set[str]: ...
    def save(self, changes: Changes) -> None: ...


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
    (Python sets signal handlers only in the main one): the tests run it in one."""
    logger.info(
        "correlator starting",
        brokers=settings.kafka_brokers,
        topic=settings.anomalies_topic,
        live_topic=settings.live_topic,
        database=settings.database_for_logs,
        resolve_after_s=settings.resolve_after_s,
        discord=settings.discord_webhook_url is not None,  # never the URL: it is the secret
        metrics_port=settings.metrics_port,
    )
    server, _ = start_http_server(settings.metrics_port, addr=settings.host)
    store = Store(settings.database_url)
    webhook = None
    if settings.discord_webhook_url is None:
        logger.warning("discord notifications off: DISCORD_WEBHOOK_URL is not set")
    else:
        webhook = Webhook(settings.discord_webhook_url, timeout_s=settings.notify_timeout_s)
    try:
        with store.lock(on_wait=lambda: logger.warning("waiting for the correlator lock")):
            consumer = Consumer(_consumer_config(settings))
            try:
                topic = settings.anomalies_topic
                partition = _partition(consumer, topic)
                _partitions(consumer, settings.live_topic)  # it must exist
                consumer.assign(places(consumer, topic, [partition], settings.start_from, stop))
                publisher = Publisher(
                    store, Producer(_producer_config(settings)), settings.live_topic
                )
                correlator = Correlator(
                    store.open_incident(),
                    resolve_after=timedelta(seconds=settings.resolve_after_s),
                )
                logger.info(
                    "correlator started",
                    open_incident=None if correlator.open is None else correlator.open.incident_id,
                )
                chores: list[Callable[[], None]] = [
                    Every(LAG_EVERY_S, partial(_update_lag, consumer)),
                    publisher,
                ]
                wakes = [publisher.wake]
                if webhook is not None:
                    notifier = Notifier(
                        store,
                        webhook,
                        every=timedelta(seconds=settings.notify_every_s),
                        max_age=timedelta(seconds=settings.notify_max_age_s),
                    )
                    chores.append(notifier)
                    wakes.append(notifier.wake)

                def on_events() -> None:
                    for wake in wakes:
                        wake()

                loop(settings, correlator, store, consumer, stop, chores, on_events)
            finally:
                consumer.close()
            logger.info("correlator stopped")
    finally:
        store.close()
        server.shutdown()
        if webhook is not None:
            webhook.close()


def loop(
    settings: Settings,
    correlator: Correlator,
    store: Incidents,
    consumer: Reader,
    stop: threading.Event,
    chores: Sequence[Callable[[], None]] = (),
    on_events: Callable[[], None] = lambda: None,
) -> None:
    """Batch after batch, until `stop` is set. After each poll, even one that brought
    nothing, the metrics are brought up to date and the chores run. `on_events` is called
    once a batch's new events are stored (the publisher and the notifier wake up)."""
    while not stop.is_set():
        messages = consumer.consume(settings.batch_messages, settings.batch_wait_ms / 1_000)
        if messages:
            started = time.perf_counter()
            correlate(correlator, store, messages)
            changes = correlator.take()
            if changes:
                store.save(changes)
                metrics.changed(changes)
                _log(changes)
                if changes.events:
                    on_events()
            # Kafka's error events alone leave nothing to mark as read.
            if any(message.error() is None for message in messages):
                consumer.commit(asynchronous=False)
            metrics.BATCH_SECONDS.observe(time.perf_counter() - started)
        metrics.state(correlator)
        for chore in chores:
            chore()


def correlate(correlator: Correlator, store: Incidents, messages: Sequence[Message]) -> None:
    """Gives the core the batch's anomalies, without repeats, and its progress markers,
    in the topic's order."""
    read: list[Anomaly | datetime] = []
    for message in messages:
        error = message.error()
        if error is None:
            if progress.is_progress(message.headers()):
                judged_until = _marker(message)
                if judged_until is not None:
                    read.append(judged_until)
            elif (anomaly := _anomaly(message)) is not None:
                read.append(anomaly)
        elif error.fatal():
            raise KafkaException(error)
        else:
            logger.warning("kafka error", err=str(error))  # librdkafka retries by itself
    ids = {item.anomaly_id for item in read if isinstance(item, Anomaly)}
    taken = store.known(ids) if ids else set()
    for item in read:
        if not isinstance(item, Anomaly):
            correlator.progress(item)
        elif item.anomaly_id in taken:
            metrics.DUPLICATES.inc()
        else:
            taken.add(item.anomaly_id)
            metrics.ANOMALIES.labels(kind=item.kind).inc()
            correlator.add(item)


def _anomaly(message: Message) -> Anomaly | None:
    try:
        return Anomaly.model_validate_json(message.value() or b"", strict=True)
    except ValidationError as exc:
        _skip(message, "message skipped: not an anomaly", exc)
        return None


def _marker(message: Message) -> datetime | None:
    """A progress marker's time: how far the detector has judged (ADR 0040)."""
    try:
        marker = DetectorProgress.model_validate_json(message.value() or b"", strict=True)
    except ValidationError as exc:
        _skip(message, "message skipped: not a progress marker", exc)
        return None
    metrics.PROGRESS_MARKERS.inc()
    return marker.judged_until


def _skip(message: Message, msg: str, exc: ValidationError) -> None:
    metrics.INVALID_MESSAGES.inc()
    logger.warning(
        msg,
        partition=message.partition(),
        offset=message.offset(),
        err=exc.errors(include_url=False, include_input=False)[0]["msg"],
    )


def _log(changes: Changes) -> None:
    """One line per event, once it is stored. Until the notifier (task 5.5 c), these
    lines are how people hear of incidents."""
    for event in changes.events:
        incident = changes.incidents[event.incident_id]
        logger.info(
            f"incident {event.kind}",  # opened, escalated, resolved: three fixed texts
            incident_id=incident.incident_id,
            severity=event.severity,
            services=incident.services,
            started=incident.started.isoformat(),
            last_end=incident.last_end.isoformat(),
            windows=incident.windows,
            traces=incident.traces,
            unseen=[key for key, _ in incident.top_unseen(3)],
        )


def _partition(consumer: Consumer, topic: str) -> int:
    """The topic's one partition; TopicError if it is missing or has more than one."""
    partitions = _partitions(consumer, topic)
    if len(partitions) != 1:
        raise TopicError(
            f"topic {topic}: {len(partitions)} partitions, not 1: progress markers"
            " would not follow the anomalies they cover (ADR 0040)"
        )
    [partition] = partitions
    return partition


def _partitions(consumer: Consumer, topic: str) -> list[int]:
    """The topic's partitions; TopicError if it is missing (topics are made only by
    deploy/redpanda/create-topics.sh, ADR 0023)."""
    found = consumer.list_topics(topic, timeout=10).topics.get(topic)
    if found is None or found.error is not None or not found.partitions:
        problem = "missing" if found is None or found.error is None else found.error.str()
        raise TopicError(f"topic {topic}: {problem}")
    return sorted(int(partition) for partition in found.partitions)


def places(
    consumer: Positions,
    topic: str,
    partitions: Sequence[int],
    start_from: Literal["latest", "earliest"],
    stop: threading.Event,
) -> list[TopicPartition]:
    """Where to read on in each partition: after the last message marked as read, or, with
    nothing marked yet, at the topic's newest or oldest one.

    librdkafka would ask for this by itself, but only once. A Redpanda that has just started
    may answer that it is not ready, and librdkafka then never reads anything, while the
    service looks healthy. So it is asked here, again and again; after READY_WITHIN_S the
    error stops the service. No positions if `stop` is set meanwhile."""
    wanted = [TopicPartition(topic, partition) for partition in partitions]
    give_up = time.monotonic() + READY_WITHIN_S
    while not stop.is_set():
        try:
            found = []
            for marked in consumer.committed(wanted, timeout=ASK_TIMEOUT_S):
                if marked.error is not None:
                    raise KafkaException(marked.error)
                offset = marked.offset
                if offset < 0:  # nothing marked as read yet
                    oldest, newest = consumer.get_watermark_offsets(marked, timeout=ASK_TIMEOUT_S)
                    offset = oldest if start_from == "earliest" else newest
                found.append(TopicPartition(topic, marked.partition, offset))
            return found
        except KafkaException as exc:
            if time.monotonic() >= give_up:
                raise
            logger.warning("waiting for kafka to say where to read on", err=str(exc))
            stop.wait(ASK_AGAIN_S)
    return []


def _update_lag(consumer: Consumer) -> None:
    """Messages after the last one marked as read (or, with nothing marked yet, after
    where reading starts: a new group starts at the end)."""
    assignment = consumer.assignment()
    if not assignment:
        return
    try:
        starts = {p.partition: p.offset for p in consumer.position(assignment)}
        for partition in consumer.committed(assignment, timeout=1.0):
            low, high = consumer.get_watermark_offsets(partition, timeout=1.0)
            read_up_to = partition.offset
            if read_up_to < 0:  # nothing marked as read yet
                read_up_to = max(starts.get(partition.partition, -1), low)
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
        # Marked as read only once its changes are stored (the top of this file).
        "enable.auto.commit": False,
        # A group with nothing marked as read: new anomalies only, or Redpanda's oldest.
        "auto.offset.reset": settings.start_from,
        "error_cb": _kafka_error,
        "logger": _librdkafka_logger(),
    }


def _producer_config(settings: Settings) -> dict[str, object]:
    return {
        "bootstrap.servers": settings.kafka_brokers,
        "client.id": SERVICE,
        # Retries never repeat or reorder an event within the partition.
        "enable.idempotence": True,
        "linger.ms": 5,  # a few events at a time, and the dashboards want them now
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
        logger.info("correlator stopping", signal=signal.Signals(signum).name)
        stop.set()

    return {signum: signal.signal(signum, handle) for signum in (signal.SIGTERM, signal.SIGINT)}
