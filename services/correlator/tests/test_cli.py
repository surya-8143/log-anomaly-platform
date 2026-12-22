"""`correlator migrate` and `correlator run`, as Compose runs them: an exit code, and a
JSON line saying why."""

from __future__ import annotations

import json
import socket
from typing import Any

import pytest

from correlator.cli import main
from correlator.config import Settings
from ingestor_testing import Database


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """No setting from the laptop's environment leaks in."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def logged(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def a_closed_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port: int = probe.getsockname()[1]
    return port


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("DATABASE_URL", "sqlite:///incidents.db", "DATABASE_URL: Value error, must start with"),
        ("DATABASE_URL", "not a url", "DATABASE_URL: Value error, not a database URL"),
        ("LOG_LEVEL", "verbose", "LOG_LEVEL: Input should be"),
        ("START_FROM", "middle", "START_FROM: Input should be 'latest' or 'earliest'"),
        ("BATCH_MESSAGES", "0", "BATCH_MESSAGES: Input should be greater than or equal to 1"),
        ("RESOLVE_AFTER_S", "30", "RESOLVE_AFTER_S: Input should be greater than or equal to 60"),
        ("ANOMALIES_TOPIC", "", "ANOMALIES_TOPIC: String should have at least 1 character"),
        ("NOTIFY_EVERY_S", "0.5", "NOTIFY_EVERY_S: Input should be greater than or equal to 1"),
        ("NOTIFY_MAX_AGE_S", "10", "NOTIFY_MAX_AGE_S: Input should be greater than or equal"),
    ],
)
def test_invalid_settings_stop_with_exit_code_2(
    name: str, value: str, problem: str, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv(name, value)

    assert main(["migrate"]) == 2

    [line] = logged(capsys)
    assert line["level"] == "fatal"  # ADR 0014's name for critical
    assert line["msg"] == "invalid settings"
    assert problem in line["detail"]


def test_the_defaults_are_the_laptops() -> None:
    settings = Settings()

    assert (settings.kafka_brokers, settings.anomalies_topic, settings.group_id) == (
        "127.0.0.1:19092", "anomalies", "correlator",
    )  # fmt: skip
    assert (settings.start_from, settings.resolve_after_s, settings.metrics_port) == (
        "latest", 180, 8140,
    )  # fmt: skip
    assert "platform-local" not in settings.database_for_logs


SECRET = "the-secret-token-part"


@pytest.mark.parametrize(
    "url",
    [
        f"http://discord.com/api/webhooks/123/{SECRET}",  # not https
        f"https://example.com/api/webhooks/123/{SECRET}",  # not Discord
        f"https://discord.com/api/channels/123/{SECRET}",  # not a webhook
        f"https://discord.com/api/webhooks/not-a-number/{SECRET}",
        f"https://discord.com.example.com/api/webhooks/123/{SECRET}",
    ],
)
def test_a_wrong_webhook_url_stops_it_without_showing_the_url(
    url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", url)

    assert main(["migrate"]) == 2

    out = capsys.readouterr().out
    [line] = [json.loads(one) for one in out.splitlines()]
    assert "DISCORD_WEBHOOK_URL: Value error, not a Discord webhook URL" in line["detail"]
    assert SECRET not in out


@pytest.mark.parametrize(
    "url",
    [
        "https://discord.com/api/webhooks/123456789/AbC-dEf_123",
        "https://discordapp.com/api/webhooks/123/token",
        "https://ptb.discord.com/api/v10/webhooks/123/token/",
        "http://127.0.0.1:8999/api/webhooks/1/token",  # a fake on this machine (tests)
    ],
)
def test_a_discord_webhook_url_is_taken_and_kept_secret(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", url)

    settings = Settings()

    assert settings.discord_webhook_url is not None
    assert settings.discord_webhook_url.get_secret_value() == url
    assert "token" not in repr(settings)
    assert "token" not in str(settings.discord_webhook_url)


@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_webhook_url_means_no_notifications(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", value)  # as .env.example leaves it

    assert Settings().discord_webhook_url is None


def test_migrate_says_which_revision_and_hides_the_password(
    database: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", database.url)

    assert main(["migrate"]) == 0

    [line] = logged(capsys)
    assert (line["msg"], line["revision"], line["service"]) == ("database migrated", "0003",
                                                                "correlator")  # fmt: skip
    assert "platform-test" not in json.dumps(line)
    assert "***" in line["database"]


def test_migrate_without_a_database_stops_with_exit_code_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"postgresql+psycopg://platform:secret@127.0.0.1:{a_closed_port()}/platform"
    monkeypatch.setenv("DATABASE_URL", url)

    assert main(["migrate"]) == 1

    [line] = logged(capsys)
    assert line["msg"] == "database migration failed"
    assert "secret" not in json.dumps(line)


def test_a_command_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_:
        main([])

    assert exit_.value.code == 2


def test_run_without_a_database_stops_with_exit_code_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"postgresql+psycopg://platform:secret@127.0.0.1:{a_closed_port()}/platform"
    for name, value in {"DATABASE_URL": url, "HOST": "127.0.0.1", "METRICS_PORT": "0"}.items():
        monkeypatch.setenv(name, value)

    assert main(["run"]) == 1

    *_, line = logged(capsys)
    assert (line["level"], line["msg"]) == ("fatal", "correlator failed")
    assert "secret" not in capsys.readouterr().out + json.dumps(line)
