"""The correlator's settings: environment variables, with defaults for the laptop."""

import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError

from py_common.logs import LogLevel

SERVICE = "correlator"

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


# Where Discord serves webhooks; plain http to this machine is for tests and fakes.
DISCORD_HOSTS = frozenset({"discord.com", "discordapp.com", "ptb.discord.com",
                           "canary.discord.com"})  # fmt: skip
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
WEBHOOK_PATH = re.compile(r"/api(/v\d+)?/webhooks/\d+/[A-Za-z0-9_-]+/?")


def _webhook_url(value: SecretStr | None) -> SecretStr | None:
    """A Discord webhook URL, or None when unset or empty. The messages never quote the
    value: it is a secret."""
    if value is None or not value.get_secret_value().strip():
        return None
    url = value.get_secret_value().strip()
    parts = urlsplit(url)
    discord = parts.scheme == "https" and parts.hostname in DISCORD_HOSTS
    local = parts.scheme == "http" and parts.hostname in LOCAL_HOSTS
    if not (discord or local) or not WEBHOOK_PATH.fullmatch(parts.path):
        raise ValueError(
            "not a Discord webhook URL (https://discord.com/api/webhooks/<id>/<token>)"
        )
    return SecretStr(url)


class Settings(BaseSettings):
    """Read from environment variables of the same name in capitals, such as DATABASE_URL."""

    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    # Programs on the laptop reach Redpanda on 127.0.0.1:19092; containers on redpanda:9092.
    kafka_brokers: str = Field(default="127.0.0.1:19092", min_length=1)
    anomalies_topic: str = Field(default="anomalies", min_length=1)
    # Where incident events go for the dashboards (ADR 0055).
    live_topic: str = Field(default="events.live", min_length=1)
    # Redpanda remembers, for this group, how far the anomalies topic was read.
    group_id: str = Field(default="correlator", min_length=1)
    # Where a group with nothing marked as read starts: at new anomalies (latest), or at
    # the oldest Redpanda still keeps (earliest: a week of anomalies, ADR 0023), which
    # makes incidents of all of them.
    start_from: Literal["latest", "earliest"] = "latest"
    # One batch: up to this many messages, or what arrived within batch_wait_ms. Its
    # incidents are stored before it is marked as read.
    batch_messages: int = Field(default=1_000, ge=1, le=100_000)
    batch_wait_ms: int = Field(default=500, ge=1, le=60_000)
    # An incident resolves once the detector has judged this long past the end of its
    # latest anomaly with no new one: 3 minutes, the plan's "3 normal windows" (ADR 0041).
    resolve_after_s: int = Field(default=180, ge=60, le=86_400)
    database_url: Annotated[str, AfterValidator(_database_url)] = DEFAULT_DATABASE_URL
    # Discord (ADR 0042): the webhook incident events are posted to. The URL is the
    # secret: anyone who has it can post to the channel. The user creates it and puts it
    # in .env; unset or empty, notifications are off and incidents are only logged.
    discord_webhook_url: Annotated[SecretStr | None, AfterValidator(_webhook_url)] = None
    # At most one message per this many seconds, with up to 10 events in it (Discord
    # takes 30 messages a minute per channel).
    notify_every_s: float = Field(default=5.0, ge=1.0, le=3_600.0)
    # Events older than this when they could be sent are dropped, not sent: after a long
    # outage, or once a webhook is set, nobody wants an hour-old "opened".
    notify_max_age_s: int = Field(default=3_600, ge=60, le=7 * 86_400)
    # How long one request to Discord may take; the loop waits for it.
    notify_timeout_s: float = Field(default=10.0, ge=1.0, le=60.0)
    # Prometheus metrics on http://HOST:METRICS_PORT/metrics.
    host: str = "0.0.0.0"  # noqa: S104 (in a container, every interface is the point)
    metrics_port: int = Field(default=8140, ge=0, le=65_535)
    log_level: LogLevel = "info"

    @property
    def database_for_logs(self) -> str:
        """The database URL without its password."""
        return make_url(self.database_url).render_as_string(hide_password=True)
