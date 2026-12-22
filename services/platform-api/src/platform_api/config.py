"""platform-api's settings: environment variables, with defaults for the laptop."""

import re
from typing import Annotated, Self

from pydantic import AfterValidator, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import URL, make_url
from sqlalchemy.exc import ArgumentError

from platform_api.passwords import MIN_LENGTH
from platform_api.store import USERNAME
from platform_api.users import DEMO
from py_common.logs import LogLevel

SERVICE = "platform-api"
# Every route but the probes lives under it, so the dashboard and the API share one
# website: its pages have paths of their own (ADR 0062).
PREFIX = "/api"
# A role name that needs no quoting in SQL: what `platform-api migrate` creates.
ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")

# The laptop's platform-db (Compose publishes it on port 5434). In Compose, both name
# platform-db.
DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://platform_api:platform-api-local@127.0.0.1:5434/platform"
)
DEFAULT_ADMIN_DATABASE_URL = "postgresql+psycopg://platform:platform-local@127.0.0.1:5434/platform"
# HS256 wants a key at least as long as its hash: 32 bytes.
JWT_SECRET_MIN_LENGTH = 32
# An origin, as a browser sends it: scheme, host and maybe a port, no path.
ORIGIN = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")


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
    # with DATABASE_URL's name and password, and the `api` schema. The serving container
    # does not get it.
    admin_database_url: Annotated[str, AfterValidator(_database_url)] = DEFAULT_ADMIN_DATABASE_URL
    # The dashboard's admin account (ADR 0048), which `platform-api migrate` creates or
    # updates. The user puts the password in .env; empty: no admin account is set up.
    api_admin_username: str = "admin"
    api_admin_password: SecretStr | None = None
    # Signs the access and refresh tokens (ADR 0049); the user puts it in .env. Needed by
    # `platform-api serve` only. Whoever has it can sign in as anyone.
    jwt_secret: SecretStr | None = None
    access_token_minutes: int = Field(default=15, ge=1, le=60)
    refresh_token_days: int = Field(default=7, ge=1, le=30)
    # The refresh cookie is sent over HTTPS only. Browsers count http://127.0.0.1 and
    # http://localhost as secure, so it works on the laptop too.
    cookie_secure: bool = True
    # The "Try the demo" button: POST /api/auth/demo signs in as the demo viewer.
    demo_enabled: bool = True
    # MLflow's tracking server, for GET /api/models (ADR 0053). Compose: http://mlflow:5000.
    registry_url: str = Field(default="http://127.0.0.1:5000", min_length=1)
    registry_timeout_s: float = Field(default=5.0, gt=0, le=60)
    # chaos-controller, for /api/chaos (ADR 0054). Compose: http://chaos-controller:8120. Its
    # token is the user's FAULT_TOKEN from .env, the one the controller itself checks;
    # empty: the API lists faults but cannot ask for the scenarios or start one.
    chaos_url: str = Field(default="http://127.0.0.1:8120", min_length=1)
    fault_token: SecretStr | None = None
    # Starting a fault can take a while (stopping a container, a crash loop's first kill).
    chaos_timeout_s: float = Field(default=30.0, gt=0, le=120)
    # The live feed, /api/ws/live (ADR 0056): one Kafka reader per process, from the newest
    # message of three topics. Compose: redpanda:9092. Without Redpanda, the feed waits
    # and every other route works.
    kafka_brokers: str = Field(default="127.0.0.1:19092", min_length=1)
    live_logs_topic: str = Field(default="logs.parsed", min_length=1)
    live_anomalies_topic: str = Field(default="anomalies", min_length=1)
    live_events_topic: str = Field(default="events.live", min_length=1)
    live_max_connections: int = Field(default=100, ge=1, le=10_000)
    # Messages waiting for one dashboard; a dashboard that falls further behind is told
    # how many it missed.
    live_queue: int = Field(default=1_000, ge=10, le=100_000)
    live_sign_in_s: float = Field(default=5.0, gt=0, le=60)  # for the first message
    # Rate limits (ADR 0058), a minute: /api/auth per client address (sign-in tries, demo
    # tokens, refreshes), the rest per user, or per address without a token.
    sign_in_per_minute: int = Field(default=10, ge=1, le=1_000_000)
    requests_per_minute: int = Field(default=300, ge=1, le=1_000_000)
    # Pages of other origins that may call the API from a browser (CORS, ADR 0058), comma
    # separated, such as the dashboard's dev server: http://localhost:5173. Empty: pages
    # of the API's own origin only.
    cors_origins: Annotated[list[str], NoDecode] = []
    host: str = "127.0.0.1"  # Compose: 0.0.0.0
    port: int = Field(default=8150, ge=0, le=65_535)
    # Prometheus metrics (ADR 0059), on a port of their own: the API's will be public.
    metrics_port: int = Field(default=8151, ge=0, le=65_535)
    log_level: LogLevel = "info"

    @field_validator("api_admin_username")
    @classmethod
    def _plain_username(cls, value: str) -> str:
        if not re.fullmatch(USERNAME, value):
            raise ValueError("must be 3 to 64 of a-z, 0-9, '.', '_', '-', starting with a-z or 0-9")
        if value == DEMO:
            raise ValueError("the demo account cannot be the admin")
        return value

    @field_validator("api_admin_password", "jwt_secret", "fault_token", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        return None if value == "" else value  # .env.example leaves them empty

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _comma_separated(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("cors_origins")
    @classmethod
    def _origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            if not ORIGIN.fullmatch(origin):
                raise ValueError(
                    f"{origin!r} is not an origin: scheme://host[:port], no path and no '*'"
                    " (the API takes credentials, so it names each page's origin)"
                )
        return origins

    @field_validator("jwt_secret")
    @classmethod
    def _long_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < JWT_SECRET_MIN_LENGTH:
            raise ValueError(f"must be at least {JWT_SECRET_MIN_LENGTH} characters")
        return value

    @field_validator("api_admin_password")
    @classmethod
    def _long_enough(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < MIN_LENGTH:
            raise ValueError(f"must be at least {MIN_LENGTH} characters")
        return value

    @model_validator(mode="after")
    def _a_plain_role(self) -> Self:
        own = make_url(self.database_url)
        if not ROLE_NAME.fullmatch(own.username or ""):
            raise ValueError("DATABASE_URL's user must be a plain role name (a-z, 0-9, _)")
        if not own.password:
            raise ValueError("DATABASE_URL needs a password")
        return self

    def check_owner_url(self) -> None:
        """For `migrate` only, which uses both URLs: DATABASE_URL is another role than
        ADMIN_DATABASE_URL's, in the same database. `serve` never gets the owner's URL;
        it asks Postgres instead (access.check_not_owner)."""
        own, admin = make_url(self.database_url), make_url(self.admin_database_url)
        if own.username == admin.username:
            raise ValueError(
                "DATABASE_URL must log in as the API's own role, not as platform-db's owner"
            )
        if (own.host, own.port, own.database) != (admin.host, admin.port, admin.database):
            raise ValueError("DATABASE_URL and ADMIN_DATABASE_URL must name the same database")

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
