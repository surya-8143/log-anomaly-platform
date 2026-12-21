"""The detector's settings: environment variables, with defaults for the laptop."""

from typing import Annotated

from pydantic import AfterValidator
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

    database_url: Annotated[str, AfterValidator(_database_url)] = DEFAULT_DATABASE_URL
    log_level: LogLevel = "info"

    @property
    def database_for_logs(self) -> str:
        """The database URL without its password."""
        return make_url(self.database_url).render_as_string(hide_password=True)
