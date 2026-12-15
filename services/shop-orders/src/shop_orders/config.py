"""shop-orders' settings: environment variables, with defaults for the laptop."""

from typing import Annotated

from pydantic import AfterValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError

from py_common.logs import LogLevel

SERVICE = "shop-orders"

# The laptop's database: Compose's orders-db, reached through Toxiproxy on port 5433
# (`docker compose up -d --wait orders-db toxiproxy`). In Compose, shop-orders sets
# DATABASE_URL to toxiproxy:5433 (ADR 0020).
DEFAULT_DATABASE_URL = "postgresql+psycopg://orders:orders-local@127.0.0.1:5433/orders"


def _database_url(value: str) -> str:
    try:
        url = make_url(value)
    except ArgumentError as exc:
        raise ValueError(f"not a database URL: {exc}") from exc
    if url.drivername != "postgresql+psycopg":
        raise ValueError("must start with postgresql+psycopg:// (Postgres, psycopg 3 driver)")
    return value


def _fault_token(value: SecretStr) -> SecretStr:
    length = len(value.get_secret_value())
    if length and not 16 <= length <= 256:
        # The length only: the token itself never goes into a message or a log line.
        raise ValueError(
            "must be 16 to 256 characters, or empty to leave the fault hooks off; "
            f"got {length} characters"
        )
    return value


def _http_url(value: str) -> str:
    if not value.startswith(("http://", "https://")):
        raise ValueError("must start with http:// or https://")
    return value.rstrip("/")


class Settings(BaseSettings):
    """Read from environment variables of the same name in capitals, such as PORT."""

    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    host: str = "0.0.0.0"  # noqa: S104 (in a container, every interface is the point)
    port: int = Field(default=8101, ge=0, le=65_535)
    database_url: Annotated[str, AfterValidator(_database_url)] = DEFAULT_DATABASE_URL
    # How long one database step (a transaction) may take before the request gives up.
    db_timeout_ms: int = Field(default=500, ge=1, le=60_000)
    # Connections kept open to Postgres. Past this, requests wait for a free one.
    db_pool_size: int = Field(default=5, ge=1, le=100)
    payments_url: Annotated[str, AfterValidator(_http_url)] = "http://127.0.0.1:8102"
    # How long each call to shop-payments (authorize, capture) may take.
    payments_timeout_ms: int = Field(default=500, ge=1, le=60_000)
    log_level: LogLevel = "info"
    # Switches on the fault hooks (/admin/..., ADR 0018). Empty: the routes do not exist.
    fault_token: Annotated[SecretStr, AfterValidator(_fault_token)] = SecretStr("")

    @property
    def fault_hooks(self) -> bool:
        return bool(self.fault_token.get_secret_value())

    @property
    def database_for_logs(self) -> str:
        """The database URL without its password."""
        return make_url(self.database_url).render_as_string(hide_password=True)
