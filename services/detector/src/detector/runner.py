"""The detector's loop (ADR 0037): read logs.parsed, judge, store, send, mark as read.

- **One detector reads every partition** of logs.parsed (assigned by hand, not shared
  in a group): a minute's verdict needs every service's lines. It holds a lock in
  platform-db, so a second copy waits until the first stops. It asks Redpanda itself where
  to read on, until it gets an answer (ADR 0109).
- **Each partition is one of the core's sources** (detect.py): the clock follows the
  partition furthest behind, each at the later of its latest line and its latest
  progress marker (log-ingestor's, ADR 0039). A partition whose services are silent
  still moves on; one whose lines are not read yet holds the clock back.
- **Per batch:** its verdicts are stored (scores and anomalies, one transaction); the new
  anomalies are sent to the anomalies topic and marked as sent once it has confirmed
  them; then the batch is marked as read. A crash anywhere repeats work, but loses no
  stored anomaly: those not marked as sent are sent at the next start. It loses the
  windows and traces still open: after a start, the first window is a warm-up (ADR 0035).
- **A message that breaks its contract** (a line's or a progress marker's) is counted
  and skipped.
- **Progress markers on the anomalies topic** (ADR 0040): after a batch whose judged time
  entered a new window (a minute), and after that batch's anomalies, one marker says
  every verdict up to that time is made. The incident correlator resolves incidents by them.
- **On any database or Kafka error it stops** (crash-only); Compose starts it again.
- **How far the shop is from the models' training** (drift.py, ADR 0103) is told by the
  metrics, after each batch that closed a window.
- **What the next models learn from** (training.py, ADR 0104) is stored with the verdicts,
  once a minute is final, and deleted after ``TRAINING_DAYS``.
- **The challengers** (shadow.py, ADR 0106) judge each final minute after all that, and what
  they say is only stored: a new version on trial can neither alert anybody nor hold up or
  stop what the champion does.
- **The models** are the versions the registry's alias points at (champion.py, ADR
  0038). Every so often it asks again, and swaps in a version the alias has moved to,
  between two batches. What it loaded, swapped in or refused is stored as model events
  (ADR 0046): at start, and after each check.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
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

from detector import metrics
from detector.champion import MANIFESTS, TRACES, WINDOWS, Champions, Registry
from detector.config import SERVICE, Settings
from detector.detect import Detector, Finding, WindowScore
from detector.drift import LINES_OVER, SCORES_OVER, DriftWatch
from detector.lines import Line, from_event
from detector.model_events import ModelEvent
from detector.models import Models, sha256
from detector.shadow import Shadow, ShadowMinute
from detector.store import CHUNK, Store
from detector.training import TrainingMinute
from detector.verdicts import anomaly_of, kafka_key, to_json
from detector.windows import window_start
from py_common import progress
from py_common.contracts import Anomaly, DetectorProgress, IngestProgress, ParsedLogEvent
from py_common.logs import get_logger

logger = get_logger()

LAG_EVERY_S = 5.0  # how often the consumer lag metric is refreshed
# Asking where to read on, at the start (places()):
ASK_TIMEOUT_S = 5.0
ASK_AGAIN_S = 0.5
READY_WITHIN_S = 30.0
CHALLENGERS = "challengers"  # the folder of MODEL_CACHE_DIR with their copies
RETENTION_EVERY_S = 3_600.0  # how often what is too old for the training is deleted
FLUSH_TIMEOUT_S = 30.0  # how long the anomalies topic may take to confirm a chunk

# What signal.signal takes and returns.
Handler = Callable[[int, FrameType | None], Any] | int | signal.Handlers | None
Clock = Callable[[], datetime]


def wall_clock() -> datetime:
    return datetime.now(UTC)


class PublishError(RuntimeError):
    """The anomalies topic did not confirm every anomaly or progress marker sent."""


class TopicError(RuntimeError):
    """A topic the detector needs does not exist."""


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


class Writer(Protocol):
    """The part of a Kafka producer the loop uses."""

    def produce(
        self,
        topic: str,
        *,
        value: bytes,
        key: bytes | None = ...,
        headers: progress.Headers | None = ...,
        on_delivery: Callable[[KafkaError | None, Message], None],
    ) -> None: ...
    def poll(self, timeout: float) -> int: ...
    def flush(self, timeout: float) -> int: ...


class Verdicts(Protocol):
    """The part of the store the loop uses (store.py)."""

    def save(
        self,
        scores: Sequence[WindowScore],
        found: Sequence[Anomaly],
        scored_at: datetime,
        training: Sequence[TrainingMinute] = ...,
    ) -> int: ...
    def unpublished(self, limit: int = CHUNK) -> list[Anomaly]: ...
    def mark_published(self, anomaly_ids: Sequence[str], published_at: datetime) -> None: ...


class History(Protocol):
    """Where what happened to the models goes (store.py's model_events)."""

    def save_model_events(self, events: Sequence[ModelEvent]) -> None: ...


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
        "detector starting",
        brokers=settings.kafka_brokers,
        topic=settings.parsed_topic,
        anomalies_topic=settings.anomalies_topic,
        database=settings.database_for_logs,
        models_from=settings.models_from,
        registry=settings.registry_url if settings.models_from == "registry" else None,
        alias=settings.model_alias if settings.models_from == "registry" else None,
        metrics_port=settings.metrics_port,
    )
    champions = shadow = None
    if settings.models_from == "registry":
        registry = Registry(settings.registry_url)
        champions = Champions(registry, settings.model_cache_dir, settings.model_alias)
        shadow = Shadow(registry, settings.model_cache_dir / CHALLENGERS)
    server, _ = start_http_server(settings.metrics_port, addr=settings.host)
    store = Store(settings.database_url)
    try:
        with store.lock(on_wait=lambda: logger.warning("waiting for the detector lock")):
            # Under the lock: a second detector waiting for it leaves the cache alone.
            if champions is None:
                models = Models.load(settings.traces_dir, settings.windows_dir)
                store.save_model_events(from_folders(settings, wall_clock()))
            else:
                models = champions.load()
                store.save_model_events(champions.take_events())
            consumer = Consumer(_consumer_config(settings))
            producer = Producer(_producer_config(settings))
            try:
                partitions = _partitions(consumer, settings.parsed_topic)
                _partitions(consumer, settings.anomalies_topic)
                consumer.assign(
                    places(consumer, settings.parsed_topic, partitions, settings.start_from, stop)
                )
                detector = Detector(models, None, [str(p) for p in partitions], keep_training=True)
                metrics.running(models)
                watch = DriftWatch(
                    models,
                    store.last_scores(SCORES_OVER // detector.window),
                    store.last_lines(LINES_OVER // detector.window),
                )
                metrics.drift(watch.now())
                resent = publish(store, producer, settings.anomalies_topic)  # a crash's
                logger.info(
                    "detector started",
                    partitions=len(partitions),
                    services=sorted(models.windows.services),
                    patterns=len(models.traces.patterns),
                    windows_version=models.window_version,
                    traces_version=models.trace_version,
                    resent=resent,
                )
                chores = [
                    Every(LAG_EVERY_S, partial(_update_lag, consumer)),
                    Every(RETENTION_EVERY_S, partial(forget, store, settings.training_days)),
                ]
                beside = None
                if champions is not None and shadow is not None:
                    check = partial(reload, champions, detector, store)
                    chores.append(Every(settings.model_check_s, check))
                    # After the champions' check: one that was promoted is no challenger then.
                    follow = partial(follow_challengers, shadow, detector, store)
                    chores.append(Every(settings.model_check_s, follow))
                    beside = partial(judge_beside, shadow, detector, store)
                loop(settings, detector, watch, store, consumer, producer, stop, chores,
                     beside=beside)  # fmt: skip
            finally:
                consumer.close()
                producer.flush(FLUSH_TIMEOUT_S)
            logger.info("detector stopped", lines=detector.stats.lines)
    finally:
        store.close()
        server.shutdown()
        if champions is not None:
            champions.registry.close()


class Kept(Protocol):
    """Where what the training needs is kept (store.py's training tables)."""

    def drop_training(self, before: datetime) -> int: ...


def forget(store: Kept, days: int, clock: Clock = wall_clock) -> None:
    """Deletes what the training needs of the minutes more than `days` old."""
    before = clock() - timedelta(days=days)
    if minutes := store.drop_training(before):
        logger.info("old training data deleted", minutes=minutes, before=before.isoformat())


def from_folders(settings: Settings, at: datetime) -> list[ModelEvent]:
    """MODELS_FROM=folders: both models loaded with no version; their manifests' sha256
    tell which files."""
    return [
        ModelEvent(at, name, "loaded", None, sha256(folder / MANIFESTS[name]))
        for name, folder in ((TRACES, settings.traces_dir), (WINDOWS, settings.windows_dir))
    ]


def reload(champions: Champions, detector: Detector, history: History) -> None:
    """Swaps in the versions the alias points at now, if it has moved (champion.py), and
    stores what happened (refused versions too, with or without a swap). A window model
    of another window length raises WindowLengthChangedError and nothing is stored: only
    a restart can take it, and that start stores what it loads."""
    models = champions.check(detector.models)
    events = champions.take_events()
    if models is None:
        history.save_model_events(events)
        return
    before = detector.models
    detector.swap(models)
    metrics.running(models)
    for name, old, new in (
        (WINDOWS, before.window_version, models.window_version),
        (TRACES, before.trace_version, models.trace_version),
    ):
        if old != new:
            metrics.MODEL_RELOADS.labels(model=name).inc()
            logger.info("model reloaded", model=name, version=new, previous=old)
    history.save_model_events(events)


class Trials(History, Protocol):
    """Where what the challengers said goes (store.py's shadow_minutes)."""

    def save_shadow(self, minutes: Sequence[ShadowMinute]) -> None: ...


def follow_challengers(shadow: Shadow, detector: Detector, history: History) -> None:
    """Takes up or ends the trials as the registry's alias says (shadow.py)."""
    shadow.check(detector.models)
    history.save_model_events(shadow.take_events())


def judge_beside(
    shadow: Shadow, detector: Detector, store: Trials, minutes: Sequence[TrainingMinute]
) -> None:
    """Lets the challengers judge the minutes, and stores what they and the champions say."""
    store.save_shadow(shadow.judge(detector.models, minutes))
    store.save_model_events(shadow.take_events())  # one that failed is refused


def loop(
    settings: Settings,
    detector: Detector,
    watch: DriftWatch,
    store: Verdicts,
    consumer: Reader,
    producer: Writer,
    stop: threading.Event,
    chores: Sequence[Callable[[], None]] = (),
    clock: Clock = wall_clock,
    beside: Callable[[Sequence[TrainingMinute]], None] | None = None,
) -> None:
    """Batch after batch, until `stop` is set. After each poll, even one that brought
    nothing, the metrics are brought up to date and the chores run. `beside` gets the
    minutes that have become final, once all is done that they are for."""
    recorder = metrics.Recorder()
    marked: datetime | None = None  # the window of the last progress marker sent
    while not stop.is_set():
        messages = consumer.consume(settings.batch_messages, settings.batch_wait_ms / 1_000)
        if messages:
            started = time.perf_counter()
            findings = judge(detector, messages)
            training = detector.take_training()
            if findings or training:
                now = clock()
                scores = [f for f in findings if isinstance(f, WindowScore)]
                found = [a for f in findings if (a := anomaly_of(f, now)) is not None]
                metrics.scores(scores)
                watch.add(detector.models.windows, scores)
                metrics.drift(watch.now())
                _log(found)
                if store.save(scores, found, now, training):
                    publish(store, producer, settings.anomalies_topic, clock)
            judged = detector.judged_until
            if judged is not None:  # a marker once judged time enters a new window
                window = window_start(judged, detector.window)
                if marked is None or window > marked:
                    send_progress(producer, settings.anomalies_topic, judged)
                    marked = window
            # Kafka's error events alone leave nothing to mark as read.
            if any(message.error() is None for message in messages):
                consumer.commit(asynchronous=False)
            metrics.BATCH_SECONDS.observe(time.perf_counter() - started)
            if training and beside is not None:
                beside(training)
        recorder.update(detector)
        for chore in chores:
            chore()


def judge(detector: Detector, messages: Sequence[Message]) -> list[Finding]:
    """Gives each line and progress marker to the core as its partition's; returns what
    became final."""
    findings: list[Finding] = []
    for message in messages:
        source = str(message.partition())
        error = message.error()
        if error is None:
            if progress.is_progress(message.headers()):
                latest = _marker(message)
                if latest is not None:
                    findings += detector.progress(source, latest)
            elif (line := _line(message)) is not None:
                findings += detector.add(line, source)
        elif error.fatal():
            raise KafkaException(error)
        else:
            logger.warning("kafka error", err=str(error))  # librdkafka retries by itself
    return findings


def _line(message: Message) -> Line | None:
    try:
        event = ParsedLogEvent.model_validate_json(message.value() or b"", strict=True)
    except ValidationError as exc:
        _skip(message, "message skipped: not a logs.parsed event", exc)
        return None
    return from_event(event)


def _marker(message: Message) -> datetime | None:
    """A progress marker's time: the latest line log-ingestor had read (ADR 0039)."""
    try:
        marker = IngestProgress.model_validate_json(message.value() or b"", strict=True)
    except ValidationError as exc:
        _skip(message, "message skipped: not a progress marker", exc)
        return None
    metrics.PROGRESS_MARKERS.inc()
    return marker.latest


def _skip(message: Message, msg: str, exc: ValidationError) -> None:
    metrics.INVALID_MESSAGES.inc()
    logger.warning(
        msg,
        partition=message.partition(),
        offset=message.offset(),
        err=exc.errors(include_url=False, include_input=False)[0]["msg"],
    )


def publish(store: Verdicts, producer: Writer, topic: str, clock: Clock = wall_clock) -> int:
    """Sends every anomaly not sent yet, a chunk at a time, and marks each chunk as sent
    once the topic has confirmed all of it. Returns how many it sent."""
    failures: list[KafkaError] = []

    def delivered(error: KafkaError | None, _: Message) -> None:
        if error is not None:
            failures.append(error)

    sent = 0
    while chunk := store.unpublished(CHUNK):
        for anomaly in chunk:
            _produce(producer, topic, to_json(anomaly), delivered, key=kafka_key(anomaly))
        _confirm(producer, topic, "anomalies", failures)
        store.mark_published([anomaly.anomaly_id for anomaly in chunk], clock())
        metrics.PUBLISHED.inc(len(chunk))
        sent += len(chunk)
        if len(chunk) < CHUNK:
            break
    return sent


def send_progress(producer: Writer, topic: str, judged_until: datetime) -> None:
    """A progress marker on the anomalies topic (ADR 0040), once the topic has confirmed
    it: every verdict up to `judged_until` is made, and its anomalies sent before it."""
    failures: list[KafkaError] = []

    def delivered(error: KafkaError | None, _: Message) -> None:
        if error is not None:
            failures.append(error)

    marker = DetectorProgress(judged_until=judged_until).model_dump_json().encode()
    _produce(producer, topic, marker, delivered, headers=progress.HEADERS)
    _confirm(producer, topic, "progress markers", failures)


def _confirm(producer: Writer, topic: str, what: str, failures: list[KafkaError]) -> None:
    """Waits until the topic has confirmed everything sent; PublishError if it has not."""
    waiting = producer.flush(FLUSH_TIMEOUT_S)
    if failures:
        raise PublishError(
            f"{len(failures)} {what} refused by {topic}, the first with: {failures[0]}"
        )
    if waiting:
        raise PublishError(
            f"{waiting} {what} not confirmed by {topic} within {FLUSH_TIMEOUT_S:.0f} s"
        )


def _log(found: Sequence[Anomaly]) -> None:
    for anomaly in found:
        logger.info(
            "anomaly found",
            kind=anomaly.kind,
            services=anomaly.services,
            start=anomaly.start.isoformat(),
            score=anomaly.score,
            trace_id=anomaly.trace_id,
            unseen=[unseen.key for unseen in anomaly.unseen],
        )


def _produce(
    producer: Writer,
    topic: str,
    value: bytes,
    delivered: Callable[[KafkaError | None, Message], None],
    *,
    key: bytes | None = None,
    headers: progress.Headers | None = None,
) -> None:
    while True:
        try:
            producer.produce(topic, value=value, key=key, headers=headers,
                             on_delivery=delivered)  # fmt: skip
            return
        except BufferError:  # the producer's local queue is full: let it send some
            producer.poll(1.0)


def _partitions(consumer: Consumer, topic: str) -> list[int]:
    """The topic's partitions; TopicError if it does not exist (topics are made only by
    deploy/redpanda/create-topics.sh, ADR 0023)."""
    found = consumer.list_topics(topic, timeout=10).topics.get(topic)
    if found is None or found.error is not None or not found.partitions:
        problem = "missing" if found is None or found.error is None else found.error.str()
        raise TopicError(f"topic {topic}: {problem}")
    return sorted(found.partitions)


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
    """Per partition: lines in logs.parsed after the last one marked as read (or, with
    nothing marked yet, after where reading starts: a new group starts at the end)."""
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
        # Marked as read only once its verdicts are stored and sent (the top of this file).
        "enable.auto.commit": False,
        # A group with nothing marked as read: new lines only, or Redpanda's oldest.
        "auto.offset.reset": settings.start_from,
        "error_cb": _kafka_error,
        "logger": _librdkafka_logger(),
    }


def _producer_config(settings: Settings) -> dict[str, object]:
    return {
        "bootstrap.servers": settings.kafka_brokers,
        "client.id": SERVICE,
        # Retries never repeat or reorder an anomaly within the partition.
        "enable.idempotence": True,
        "linger.ms": 20,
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
        logger.info("detector stopping", signal=signal.Signals(signum).name)
        stop.set()

    return {signum: signal.signal(signum, handle) for signum in (signal.SIGTERM, signal.SIGINT)}
