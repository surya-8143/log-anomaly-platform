"""Test helpers for log-ingestor: logs.raw messages shaped as the Collector writes them,
a real Postgres (platform-db's image) with the tables migrated, a real Redpanda, and the
ingestor itself running in a thread.

Imported by name from the tests (the root pyproject adds this folder to pytest's path).
"""

import contextlib
import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import yaml
from confluent_kafka import Consumer, Producer, TopicPartition
from confluent_kafka.admin import AdminClient
from confluent_kafka.cimpl import NewTopic  # confluent_kafka.admin re-exports it unlisted
from sqlalchemy import create_engine, text
from testcontainers.community.kafka import RedpandaContainer
from testcontainers.community.postgres import PostgresContainer

from log_ingestor.cli import migrate
from log_ingestor.config import Settings
from log_ingestor.runner import serve
from py_common import progress

ROOT = Path(__file__).resolve().parents[3]
DATA = Path(__file__).parent / "data"


def compose_image(service: str) -> str:
    """The image Compose runs for a service, so the tests and the stack use the same one."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    return str(compose["services"][service]["image"])


POSTGRES_IMAGE = compose_image("platform-db")
# A real logs.raw message: four records of one checkout in shop-payments, as the
# Collector wrote them (taken from Redpanda on 2026-12-16).
SHOP_PAYMENTS = (DATA / "logs-raw-shop-payments.json").read_bytes()

# 2026-12-16 09:00:00 UTC, in nanoseconds since 1970.
T0 = 1_797_411_600_000_000_000
DAY_NS = 86_400 * 1_000_000_000


def wrap(value: Any) -> dict[str, Any]:
    """A plain value as OTLP JSON writes it."""
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int | float):
        return {"doubleValue": value}  # the Collector's JSON parser makes numbers floats
    if isinstance(value, dict):
        return {"kvlistValue": {"values": pairs(value)}}
    if isinstance(value, list):
        return {"arrayValue": {"values": [wrap(item) for item in value]}}
    return {"stringValue": str(value)}


def pairs(fields: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": key, "value": wrap(value)} for key, value in fields.items()]


def record(
    msg: str,
    time_ns: int = T0,
    level: str | None = "info",
    trace_id: str | None = None,
    span_id: str | None = None,
    stream: str = "stdout",
    **fields: Any,
) -> dict[str, Any]:
    """One log record, as the Collector makes it from a JSON line of the shop."""
    out: dict[str, Any] = {
        "timeUnixNano": str(time_ns),
        "observedTimeUnixNano": str(time_ns + 100_000_000),
        "body": {"stringValue": msg},
        "attributes": pairs({**fields, "log.iostream": stream}),
    }
    if level is not None:
        out["severityText"] = level
    if trace_id is not None:
        out["traceId"] = trace_id
    if span_id is not None:
        out["spanId"] = span_id
    return out


def message(service: str, *records: dict[str, Any]) -> bytes:
    """One logs.raw message: one service's records."""
    return json.dumps(
        {
            "resourceLogs": [
                {
                    "resource": {"attributes": pairs({"service.name": service})},
                    "scopeLogs": [{"scope": {}, "logRecords": list(records)}],
                }
            ]
        }
    ).encode()


@dataclass(frozen=True)
class Database:
    url: str

    def rows(self, sql: str, **params: Any) -> list[dict[str, Any]]:
        engine = create_engine(self.url)
        try:
            with engine.connect() as connection:
                return [dict(row) for row in connection.execute(text(sql), params).mappings()]
        finally:
            engine.dispose()

    def scalar(self, sql: str, **params: Any) -> Any:
        engine = create_engine(self.url)
        try:
            with engine.connect() as connection:
                return connection.execute(text(sql), params).scalar_one_or_none()
        finally:
            engine.dispose()

    def execute(self, sql: str) -> None:
        """Runs a statement and commits it."""
        engine = create_engine(self.url)
        try:
            with engine.begin() as connection:
                connection.execute(text(sql))
        finally:
            engine.dispose()

    def counts(self) -> list[dict[str, Any]]:
        """log_counts, in the order of its key."""
        return self.rows(
            "SELECT minute, service, template_id, lines FROM log_counts ORDER BY 1, 2, 3"
        )

    def lines_by_minute(self) -> list[dict[str, Any]]:
        """What log_counts must hold: log_events' lines counted by UTC minute, service and
        template."""
        return self.rows(
            "SELECT date_trunc('minute', time, 'UTC') AS minute, service, template_id,"
            " count(*) AS lines FROM log_events GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        )

    def partitions(self) -> list[str]:
        """The partitions of log_events, by name."""
        return [
            row["name"]
            for row in self.rows(
                "SELECT inhrelid::regclass::text AS name FROM pg_inherits"
                " WHERE inhparent = 'log_events'::regclass ORDER BY 1"
            )
        ]

    def reset(self) -> None:
        """Empty again, as just migrated: no rows, no partitions."""
        engine = create_engine(self.url)
        try:
            with engine.begin() as connection:
                for name in self.partitions():
                    connection.execute(text(f"DROP TABLE {name}"))
                connection.execute(text("TRUNCATE log_templates, parser_state, log_counts"))
        finally:
            engine.dispose()


@contextlib.contextmanager
def database_container() -> Iterator[Database]:
    """Postgres with the tables migrated. Needs Docker (the root conftest's `docker`
    fixture checks it)."""
    postgres = PostgresContainer(
        POSTGRES_IMAGE,
        username="platform",
        password="platform-test",
        dbname="platform",
        driver="psycopg",
    )
    with postgres:
        host = postgres.get_container_host_ip()
        host = "127.0.0.1" if host == "localhost" else host  # Windows: skip the IPv6 try
        port = postgres.get_exposed_port(5432)
        url = f"postgresql+psycopg://platform:platform-test@{host}:{port}/platform"
        migrate(url)
        yield Database(url)


class Redpanda(RedpandaContainer):
    """Compose's Redpanda image, for programs on this machine. Testcontainers starts it
    with the port Docker gave it as the address it tells clients to use."""

    def __init__(self) -> None:
        super().__init__(compose_image("redpanda"))

    def get_container_host_ip(self) -> str:
        host = super().get_container_host_ip()
        return "127.0.0.1" if host == "localhost" else host  # Windows: skip the IPv6 try

    def start(self, timeout: int = 60) -> Self:  # a cold laptop needs more than 10 s
        return super().start(timeout)


@dataclass(frozen=True)
class Sent:
    """One message in a topic."""

    partition: int
    key: bytes | None
    value: dict[str, Any]
    headers: list[tuple[str, progress.Value]] = field(default_factory=list)

    @property
    def is_progress(self) -> bool:
        """A progress marker on logs.parsed (ADR 0039), not a log line."""
        return progress.is_progress(self.headers)


@dataclass(frozen=True)
class Kafka:
    """What the tests do in Redpanda, around the ingestor."""

    brokers: str

    def create_topics(self, *names: str, partitions: int = 3) -> None:
        """Topics with three partitions, as deploy/redpanda/create-topics.sh makes them."""
        admin = AdminClient({"bootstrap.servers": self.brokers})
        topics = [NewTopic(name, num_partitions=partitions, replication_factor=1) for name in names]
        for future in admin.create_topics(topics).values():
            future.result(timeout=30)

    def produce(self, topic: str, *messages: bytes) -> None:
        """logs.raw messages, keyed by service as the Collector sends them."""
        producer = Producer({"bootstrap.servers": self.brokers})
        for value in messages:
            resource = json.loads(value)["resourceLogs"][0]["resource"]["attributes"]
            [service] = [a["value"]["stringValue"] for a in resource if a["key"] == "service.name"]
            producer.produce(topic, value=value, key=service.encode())
        assert producer.flush(30) == 0

    def read_all(self, topic: str) -> list[Sent]:
        """Every message in the topic, partition by partition, each in its order."""
        consumer = self._consumer("reader")
        sent = []
        try:
            for partition, (low, high) in self._watermarks(consumer, topic).items():
                if high == low:
                    continue
                consumer.assign([TopicPartition(topic, partition, low)])
                while True:
                    message = consumer.poll(10.0)
                    assert message is not None, f"{topic}[{partition}] ended early"
                    assert message.error() is None, message.error()
                    value = json.loads(message.value() or b"")
                    headers = message.headers() or []
                    pairs = list(headers.items() if isinstance(headers, dict) else headers)
                    sent.append(Sent(partition, message.key(), value, pairs))
                    if message.offset() == high - 1:
                        break
        finally:
            consumer.close()
        return sent

    def unread(self, group: str, topic: str) -> int:
        """Messages in the topic after those the consumer group marked as read."""
        consumer = self._consumer(group)
        try:
            watermarks = self._watermarks(consumer, topic)
            partitions = [TopicPartition(topic, partition) for partition in watermarks]
            unread = 0
            for committed in consumer.committed(partitions, timeout=10):
                low, high = watermarks[committed.partition]
                unread += high - (committed.offset if committed.offset >= 0 else low)
            return unread
        finally:
            consumer.close()

    def _consumer(self, group: str) -> Consumer:
        # Assigned by hand or not at all: it never joins the group, so the ingestor in
        # the same group is left alone.
        return Consumer(
            {"bootstrap.servers": self.brokers, "group.id": group, "enable.auto.commit": False}
        )

    @staticmethod
    def _watermarks(consumer: Consumer, topic: str) -> dict[int, tuple[int, int]]:
        partitions = consumer.list_topics(topic, timeout=10).topics[topic].partitions
        return {
            partition: consumer.get_watermark_offsets(TopicPartition(topic, partition), timeout=10)
            for partition in sorted(partitions)
        }


class RunningIngestor:
    """log-ingestor (runner.serve) in a thread for the length of a `with` block, then
    stopped as SIGTERM would stop it. An error that stopped it is kept in `error`."""

    def __init__(self, settings: Settings) -> None:
        self.error: Exception | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, args=(settings,), daemon=True)

    def _serve(self, settings: Settings) -> None:
        try:
            serve(settings, self._stop)
        except Exception as exc:
            self.error = exc

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop.set()
        self._thread.join(timeout=30)
        assert not self._thread.is_alive(), "the ingestor did not stop within 30 s"


def wait_until(condition: Callable[[], bool], timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, f"not within {timeout_s:.0f} s"
        time.sleep(0.2)
