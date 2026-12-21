"""`detector migrate`, as Compose will run it: an exit code, and one JSON line saying why."""

from __future__ import annotations

import json
import socket
from typing import Any

import pytest

from detector.cli import main
from detector.config import Settings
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
        ("DATABASE_URL", "sqlite:///detector.db", "DATABASE_URL: Value error, must start with"),
        ("DATABASE_URL", "not a url", "DATABASE_URL: Value error, not a database URL"),
        ("LOG_LEVEL", "verbose", "LOG_LEVEL: Input should be"),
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


def test_migrate_says_which_revision_and_hides_the_password(
    database: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", database.url)

    assert main(["migrate"]) == 0

    [line] = logged(capsys)
    assert (line["msg"], line["revision"], line["service"]) == ("database migrated", "0001",
                                                                "detector")  # fmt: skip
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
