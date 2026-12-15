"""Settings from environment variables, and the command line's answer to bad ones."""

import json

import pytest
from pydantic import ValidationError

from shop_orders.cli import main
from shop_orders.config import DEFAULT_DATABASE_URL, Settings

VARIABLES = [
    "HOST",
    "PORT",
    "DATABASE_URL",
    "DB_TIMEOUT_MS",
    "DB_POOL_SIZE",
    "PAYMENTS_URL",
    "PAYMENTS_TIMEOUT_MS",
    "LOG_LEVEL",
    "FAULT_TOKEN",
]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)


def test_defaults_for_the_laptop() -> None:
    settings = Settings()
    assert settings.port == 8101
    assert settings.database_url == DEFAULT_DATABASE_URL
    assert settings.payments_url == "http://127.0.0.1:8102"
    assert settings.db_timeout_ms == 500
    assert settings.payments_timeout_ms == 500
    assert settings.log_level == "info"
    assert not settings.fault_hooks


def test_reads_every_setting_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORT", "9000")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@toxiproxy:5433/orders")
    monkeypatch.setenv("PAYMENTS_URL", "http://shop-payments:8102/")
    monkeypatch.setenv("DB_TIMEOUT_MS", "250")
    monkeypatch.setenv("LOG_LEVEL", "warn")
    monkeypatch.setenv("FAULT_TOKEN", "a-made-up-token-16")

    settings = Settings()

    assert settings.port == 9000
    assert settings.database_url == "postgresql+psycopg://u:p@toxiproxy:5433/orders"
    assert settings.payments_url == "http://shop-payments:8102"  # trailing slash dropped
    assert settings.db_timeout_ms == 250
    assert settings.log_level == "warn"
    assert settings.fault_hooks
    assert settings.fault_token.get_secret_value() == "a-made-up-token-16"
    assert "a-made-up-token-16" not in repr(settings)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PORT", "eighty"),
        ("PORT", "70000"),
        ("DB_TIMEOUT_MS", "0"),
        ("DATABASE_URL", "not a url"),
        ("DATABASE_URL", "postgresql://u:p@db/orders"),  # no driver: psycopg 2 would be used
        ("PAYMENTS_URL", "shop-payments:8102"),
        ("LOG_LEVEL", "verbose"),
    ],
)
def test_names_the_setting_that_is_not_valid(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError, match=name.lower()):
        Settings()


@pytest.mark.parametrize("token", ["short-secret", "x" * 257])
def test_a_fault_token_of_the_wrong_length_is_refused_without_showing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], token: str
) -> None:
    monkeypatch.setenv("FAULT_TOKEN", token)

    assert main(["serve"]) == 2

    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["detail"].startswith("FAULT_TOKEN: ")
    assert "16 to 256 characters" in line["detail"]
    assert token not in line["detail"]


def test_the_password_stays_out_of_log_lines() -> None:
    settings = Settings(database_url="postgresql+psycopg://orders:s3cret@db:5432/orders")
    assert settings.database_for_logs == "postgresql+psycopg://orders:***@db:5432/orders"


def test_the_command_line_logs_bad_settings_and_exits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PORT", "eighty")

    assert main(["serve"]) == 2

    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["level"] == "fatal"
    assert line["msg"] == "invalid settings"
    assert line["detail"].startswith("PORT: ")
