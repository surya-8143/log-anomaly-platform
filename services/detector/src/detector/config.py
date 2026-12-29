"""The detector's settings: environment variables, with defaults for the laptop."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError

from py_common.logs import LogLevel

SERVICE = "detector"

# The laptop's platform-db (Compose publishes it on port 5434). In Compose, DATABASE_URL
# names platform-db.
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
    """Read from environment variables of the same name in capitals, such as DATABASE_URL."""

    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    # Programs on the laptop reach Redpanda on 127.0.0.1:19092; containers on redpanda:9092.
    kafka_brokers: str = Field(default="127.0.0.1:19092", min_length=1)
    parsed_topic: str = Field(default="logs.parsed", min_length=1)
    anomalies_topic: str = Field(default="anomalies", min_length=1)
    # Redpanda remembers, for this group, how far each partition of logs.parsed was read.
    group_id: str = Field(default="detector", min_length=1)
    # Where a group with nothing marked as read starts: at new lines (latest), or at the
    # oldest Redpanda still keeps (earliest: a day of logs.parsed, ADR 0023).
    start_from: Literal["latest", "earliest"] = "latest"
    # One batch: up to this many lines (one Kafka message each), or what arrived within
    # batch_wait_ms. Its verdicts are stored and sent before it is marked as read.
    batch_messages: int = Field(default=1_000, ge=1, le=100_000)
    batch_wait_ms: int = Field(default=500, ge=1, le=60_000)
    # Where the models come from (ADR 0038): the versions an alias points at in MLflow's
    # registry, swapped in while running when it moves; or two folders (tests, replays).
    models_from: Literal["registry", "folders"] = "registry"
    # MLflow's tracking server: on this machine, or http://mlflow:5000 in Compose.
    registry_url: str = Field(default="http://127.0.0.1:5000", min_length=1)
    model_alias: str = Field(default="champion", min_length=1)
    # The registered versions are downloaded here; the last ones loaded are loaded from
    # here again when the registry cannot be reached at start.
    model_cache_dir: Path = Path(".cache/detector-models")
    # How often the registry is asked whether the alias has moved.
    model_check_s: float = Field(default=30.0, ge=1.0, le=3_600.0)
    # The folders, with MODELS_FROM=folders (task ml:train-shop writes them).
    traces_dir: Path = Path("ml/data/models/shop_traces")
    windows_dir: Path = Path("ml/data/models/shop_windows")
    database_url: Annotated[str, AfterValidator(_database_url)] = DEFAULT_DATABASE_URL
    # Days of every minute's lines and traces, counted, kept for the training (ADR 0104);
    # what is older is deleted hourly.
    training_days: int = Field(default=28, ge=1, le=3_650)
    # Prometheus metrics on http://HOST:METRICS_PORT/metrics.
    host: str = "0.0.0.0"  # noqa: S104 (in a container, every interface is the point)
    metrics_port: int = Field(default=8130, ge=0, le=65_535)
    log_level: LogLevel = "info"

    @property
    def database_for_logs(self) -> str:
        """The database URL without its password."""
        return make_url(self.database_url).render_as_string(hide_password=True)
