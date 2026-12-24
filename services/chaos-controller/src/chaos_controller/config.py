"""chaos-controller's settings: environment variables, with defaults for the laptop."""

from typing import Annotated

from pydantic import AfterValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError

from py_common.logs import LogLevel

SERVICE = "chaos-controller"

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
    """Read from environment variables of the same name in capitals, such as FAULT_TOKEN.
    The defaults reach the shop and Toxiproxy as Compose publishes them on this machine."""

    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    # The shop's fault hooks need it (ADR 0018), and so does this service's own API: who
    # may switch on a fault in one service may switch it on through the controller.
    fault_token: SecretStr = Field(min_length=16, max_length=256)
    database_url: Annotated[str, AfterValidator(_database_url)] = DEFAULT_DATABASE_URL
    toxiproxy_url: str = "http://127.0.0.1:8474"
    toxiproxy_proxy: str = "orders-db"  # deploy/toxiproxy/toxiproxy.json
    storefront_url: str = "http://127.0.0.1:8100"
    orders_url: str = "http://127.0.0.1:8101"
    payments_url: str = "http://127.0.0.1:8102"
    # Only this Compose project's containers are ever touched (backend.py).
    compose_project: str = Field(default="log-anomaly-platform", min_length=1)
    # In Kubernetes, its API: a crash then deletes the service's pods in the shop's namespace
    # instead of killing its containers.
    kubernetes_url: str = ""
    shop_namespace: str = Field(default="shop", min_length=1)
    host: str = "0.0.0.0"  # noqa: S104 (in a container, every interface is the point)
    port: int = Field(default=8120, ge=0, le=65_535)
    log_level: LogLevel = "info"

    @property
    def crashes_in(self) -> str:
        """Where a crash finds the shop's services."""
        if self.kubernetes_url:
            return f"Kubernetes namespace {self.shop_namespace}"
        return f"Compose project {self.compose_project}"

    @property
    def database_for_logs(self) -> str:
        """The database URL without its password."""
        return make_url(self.database_url).render_as_string(hide_password=True)
