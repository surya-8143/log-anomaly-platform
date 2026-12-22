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
        (OWNER, "must log in as the API's own role, not as platform-db's owner"),
        ("postgresql+psycopg://Platform-API:x@127.0.0.1:5434/platform", "a plain role name"),
        ("postgresql+psycopg://platform_api@127.0.0.1:5434/platform", "needs a password"),
        ("postgresql+psycopg://platform_api:x@127.0.0.1:5434/other", "the same database"),
        ("postgresql://platform_api:x@127.0.0.1:5434/platform", "postgresql+psycopg://"),
    ],
)
def test_a_database_url_that_is_not_the_apis_own_is_refused(
    url: str, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", url)

    with pytest.raises(ValidationError, match=re.escape(problem)):
        Settings()
