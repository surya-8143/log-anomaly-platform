"""Test helpers for log-ingestor: logs.raw messages shaped as the Collector writes them,
and a real Postgres (platform-db's image) with the tables migrated.

Imported by name from the tests (the root pyproject adds this folder to pytest's path).
"""

import contextlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from testcontainers.community.postgres import PostgresContainer

from log_ingestor.cli import migrate

POSTGRES_IMAGE = "postgres:17-alpine"  # the same image as Compose's platform-db
DATA = Path(__file__).parent / "data"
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
                connection.execute(text("TRUNCATE log_templates, parser_state"))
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
