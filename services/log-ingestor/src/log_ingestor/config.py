"""log-ingestor's settings: environment variables, with defaults for the laptop."""

from typing import Annotated

from pydantic import AfterValidator, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError

from py_common.logs import LogLevel

SERVICE = "log-ingestor"

# The laptop's database: Compose's platform-db, published on port 5434
# (`docker compose up -d --wait platform-db`). In Compose, DATABASE_URL names platform-db.
DEFAULT_DATABASE_URL = "postgresql+psycopg://platform:platform-local@127.0.0.1:5434/platform"


def _database_url(value: str) -> str:
    try:
        url = make_url(value)
    except ArgumentError as exc:
        raise ValueError(f"not a database URL: {exc}") from exc
    if url.drivername != "postgresql+psycopg":
        raise ValueError("must start with postgresql+psycopg:// (Postgres, psycopg 3 driver)")
    return value


class Settings(BaseSettings):
    """Read from environment variables of the same name in capitals, such as KAFKA_BROKERS."""

    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    # Programs on the laptop reach Redpanda on 127.0.0.1:19092; containers on redpanda:9092.
    kafka_brokers: str = Field(default="127.0.0.1:19092", min_length=1)
    raw_topic: str = Field(default="logs.raw", min_length=1)
    parsed_topic: str = Field(default="logs.parsed", min_length=1)
    # The consumer group: Redpanda remembers, per group, how far logs.raw has been read.
    group_id: str = Field(default="log-ingestor", min_length=1)
    # One batch: up to this many Kafka messages (each holds many log records), or what
    # arrived within batch_wait_ms, whichever comes first. The Collector already waits up
    # to 1 s to fill a message (ADR 0024): a short wait here keeps lines within ~2 s.
    batch_messages: int = Field(default=100, ge=1, le=10_000)
    batch_wait_ms: int = Field(default=500, ge=1, le=60_000)
    database_url: Annotated[str, AfterValidator(_database_url)] = DEFAULT_DATABASE_URL
    # Days of log lines kept in the database, at least (ADR 0028). Older days are dropped
    # whole, once an hour. Postgres needs about 250 MB per day of the shop's traffic.
    retention_days: int = Field(default=7, ge=1, le=3_650)
    # Prometheus metrics on http://HOST:METRICS_PORT/metrics.
    host: str = "0.0.0.0"  # noqa: S104 (in a container, every interface is the point)
    metrics_port: int = Field(default=8110, ge=0, le=65_535)
    log_level: LogLevel = "info"

    @property
    def database_for_logs(self) -> str:
        """The database URL without its password."""
        return make_url(self.database_url).render_as_string(hide_password=True)
