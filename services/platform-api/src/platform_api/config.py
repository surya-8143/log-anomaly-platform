"""platform-api's settings: environment variables, with defaults for the laptop."""

import re
from typing import Annotated, Self

from pydantic import AfterValidator, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL, make_url
from sqlalchemy.exc import ArgumentError

from platform_api.passwords import MIN_LENGTH
from platform_api.store import USERNAME
from platform_api.users import DEMO
from py_common.logs import LogLevel

SERVICE = "platform-api"
# A role name that needs no quoting in SQL: what `platform-api migrate` creates.
ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")

# The laptop's platform-db (Compose publishes it on port 5434). In Compose, both name
# platform-db.
DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://platform_api:platform-api-local@127.0.0.1:5434/platform"
)
DEFAULT_ADMIN_DATABASE_URL = "postgresql+psycopg://platform:platform-local@127.0.0.1:5434/platform"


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

    # hide_input_in_errors: an error names the setting and the problem, never the value,
    # which may be a password.
    model_config = SettingsConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)

    # The API's own login (ADR 0047): a role that reads every schema and writes only `api`.
    database_url: Annotated[str, AfterValidator(_database_url)] = DEFAULT_DATABASE_URL
    # platform-db's owner, used by `platform-api migrate` alone: it creates the role above,
    # with DATABASE_URL's name and password, and the `api` schema.
    admin_database_url: Annotated[str, AfterValidator(_database_url)] = DEFAULT_ADMIN_DATABASE_URL
    # The dashboard's admin account (ADR 0048), which `platform-api migrate` creates or
    # updates. The user puts the password in .env; empty: no admin account is set up.
    api_admin_username: str = "admin"
    api_admin_password: SecretStr | None = None
    log_level: LogLevel = "info"

    @field_validator("api_admin_username")
    @classmethod
    def _plain_username(cls, value: str) -> str:
        if not re.fullmatch(USERNAME, value):
            raise ValueError("must be 3 to 64 of a-z, 0-9, '.', '_', '-', starting with a-z or 0-9")
        if value == DEMO:
            raise ValueError("the demo account cannot be the admin")
        return value

    @field_validator("api_admin_password", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        return None if value == "" else value  # .env.example leaves it empty

    @field_validator("api_admin_password")
    @classmethod
    def _long_enough(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < MIN_LENGTH:
            raise ValueError(f"must be at least {MIN_LENGTH} characters")
        return value

    @model_validator(mode="after")
    def _its_own_role(self) -> Self:
        own, admin = make_url(self.database_url), make_url(self.admin_database_url)
        if not ROLE_NAME.fullmatch(own.username or ""):
            raise ValueError("DATABASE_URL's user must be a plain role name (a-z, 0-9, _)")
        if not own.password:
            raise ValueError("DATABASE_URL needs a password")
        if own.username == admin.username:
            raise ValueError(
                "DATABASE_URL must log in as the API's own role, not as platform-db's owner"
            )
        if (own.host, own.port, own.database) != (admin.host, admin.port, admin.database):
            raise ValueError("DATABASE_URL and ADMIN_DATABASE_URL must name the same database")
        return self

    @property
    def role(self) -> str:
        """The API's role: DATABASE_URL's user."""
        return str(make_url(self.database_url).username)

    @property
    def database_for_logs(self) -> str:
        return _without_password(make_url(self.database_url))

    @property
    def admin_database_for_logs(self) -> str:
        return _without_password(make_url(self.admin_database_url))


def _without_password(url: URL) -> str:
    return url.render_as_string(hide_password=True)
