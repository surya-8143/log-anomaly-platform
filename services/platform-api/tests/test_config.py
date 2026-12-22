"""platform-api's settings: the API logs in as its own role, never as platform-db's owner."""

import re

import pytest
from pydantic import ValidationError

from platform_api.config import Settings

OWNER = "postgresql+psycopg://platform:platform-local@127.0.0.1:5434/platform"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """No setting from the laptop's environment leaks in."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def test_the_defaults_are_the_laptops_platform_db() -> None:
    settings = Settings()

    assert settings.role == "platform_api"
    assert settings.database_for_logs == (
        "postgresql+psycopg://platform_api:***@127.0.0.1:5434/platform"
    )
    assert settings.admin_database_for_logs == (
        "postgresql+psycopg://platform:***@127.0.0.1:5434/platform"
    )


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        ("postgresql+psycopg://Platform-API:x@127.0.0.1:5434/platform", "a plain role name"),
        ("postgresql+psycopg://platform_api@127.0.0.1:5434/platform", "needs a password"),
        ("postgresql://platform_api:x@127.0.0.1:5434/platform", "postgresql+psycopg://"),
    ],
)
def test_a_database_url_that_is_not_a_plain_role_is_refused(
    url: str, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", url)

    with pytest.raises(ValidationError, match=re.escape(problem)):
        Settings()


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        (OWNER, "must log in as the API's own role, not as platform-db's owner"),
        ("postgresql+psycopg://platform_api:x@127.0.0.1:5434/other", "the same database"),
    ],
)
def test_migrate_refuses_urls_that_are_not_the_owners_and_the_roles_pair(
    url: str, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", url)
    settings = Settings()

    with pytest.raises(ValueError, match=re.escape(problem)):
        settings.check_owner_url()


def test_serving_needs_no_owner_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """As in Compose: the serving container gets DATABASE_URL only, in platform-db."""
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+psycopg://platform_api:x@platform-db:5432/platform"
    )

    assert Settings().role == "platform_api"


def test_no_admin_password_means_none(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().api_admin_password is None
    monkeypatch.setenv("API_ADMIN_PASSWORD", "")  # as .env.example leaves it

    settings = Settings()

    assert settings.api_admin_password is None
    assert settings.api_admin_username == "admin"


def test_the_admin_password_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_ADMIN_PASSWORD", "a long admin password")

    settings = Settings()

    assert settings.api_admin_password is not None
    assert settings.api_admin_password.get_secret_value() == "a long admin password"
    assert "a long admin password" not in repr(settings)


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("API_ADMIN_PASSWORD", "eleven char", "at least 12 characters"),
        ("API_ADMIN_USERNAME", "Admin", "3 to 64 of a-z"),
        ("API_ADMIN_USERNAME", "ad", "3 to 64 of a-z"),
        ("API_ADMIN_USERNAME", "demo", "the demo account cannot be the admin"),
    ],
)
def test_an_admin_account_the_database_would_refuse_is_refused(
    name: str, value: str, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError, match=re.escape(problem)):
        Settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("API_ADMIN_PASSWORD", "short-secret"[:11]),
        ("DATABASE_URL", "postgresql://platform_api:hush-hush@127.0.0.1:5434/platform"),
        ("ADMIN_DATABASE_URL", "not a url, hush-hush"),
    ],
)
def test_an_error_never_shows_the_value(
    name: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError) as refused:
        Settings()

    secret = "short-secr" if name == "API_ADMIN_PASSWORD" else "hush-hush"
    assert secret not in str(refused.value)
    assert secret not in repr(refused.value.errors(include_input=False))  # what cli.py logs


def test_the_jwt_secret_is_optional_hidden_and_long(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().jwt_secret is None
    monkeypatch.setenv("JWT_SECRET", "")  # as .env.example leaves it
    assert Settings().jwt_secret is None

    monkeypatch.setenv("JWT_SECRET", "x" * 31)
    with pytest.raises(ValidationError, match="at least 32 characters") as refused:
        Settings()
    assert "x" * 31 not in str(refused.value)

    monkeypatch.setenv("JWT_SECRET", "y" * 32)
    assert "y" * 32 not in repr(Settings())


def test_the_server_defaults_are_the_laptops() -> None:
    settings = Settings()

    assert (settings.host, settings.port) == ("127.0.0.1", 8150)
    assert (settings.access_token_minutes, settings.refresh_token_days) == (15, 7)
    assert settings.cookie_secure
    assert settings.demo_enabled


def test_the_rate_limits_default_to_10_sign_ins_and_300_requests() -> None:
    settings = Settings()

    assert (settings.sign_in_per_minute, settings.requests_per_minute) == (10, 300)


def test_cors_origins_are_comma_separated_and_none_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings().cors_origins == []
    monkeypatch.setenv("CORS_ORIGINS", "")
    assert Settings().cors_origins == []

    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173, https://dash.example.org")

    assert Settings().cors_origins == ["http://localhost:5173", "https://dash.example.org"]


@pytest.mark.parametrize(
    "origin", ["*", "http://localhost:5173/", "https://x.example/path", "localhost:5173", "ftp://x"]
)
def test_a_cors_origin_must_be_an_origin_and_never_any(
    monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    monkeypatch.setenv("CORS_ORIGINS", f"http://localhost:5173,{origin}")

    with pytest.raises(ValidationError, match="is not an origin"):
        Settings()
