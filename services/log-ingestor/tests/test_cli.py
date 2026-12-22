"""The command line as Compose runs it: `log-ingestor migrate`, then `log-ingestor run`.

Each command ends with an exit code and says why in one JSON line. On any failure `run`
stops with exit code 1 (crash-only): Compose starts it again.
"""

import json
import signal
import socket
from typing import Any

import pytest

from ingestor_testing import Database
from log_ingestor.cli import main
from log_ingestor.config import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """No setting from the laptop's environment leaks in."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def logged(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def a_closed_port() -> int:
    """A port where nothing listens: one that was just free."""
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port: int = probe.getsockname()[1]
    return port


def no_database() -> str:
    return f"postgresql+psycopg://platform:unused@127.0.0.1:{a_closed_port()}/platform"


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("DATABASE_URL", "sqlite:///logs.db", "DATABASE_URL: Value error, must start with"),
        ("BATCH_MESSAGES", "0", "BATCH_MESSAGES: Input should be greater than or equal to 1"),
        ("LOG_LEVEL", "verbose", "LOG_LEVEL: Input should be"),
    ],
)
def test_invalid_settings_stop_with_exit_code_2(
    name: str,
    value: str,
    problem: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(name, value)

    assert main(["run"]) == 2

    [line] = logged(capsys)
    assert line["msg"] == "invalid settings"
    assert line["level"] == "fatal"
    assert problem in line["detail"]


def test_migrate_brings_the_database_up_to_date(
    database: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", database.url)

    assert main(["migrate"]) == 0

    line = logged(capsys)[-1]
    assert line["msg"] == "database migrated"
    assert line["revision"] == "0002"
    assert "platform-test" not in line["database"]  # no password in logs


def test_migrate_fails_in_one_line_without_a_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", no_database())

    assert main(["migrate"]) == 1

    [line] = logged(capsys)
    assert line["msg"] == "database migration failed"
    assert line["err"]["type"] == "OperationalError"


def test_run_stops_with_exit_code_1_without_a_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    handlers = {signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGINT)}
    monkeypatch.setenv("DATABASE_URL", no_database())
    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setenv("METRICS_PORT", "0")

    assert main(["run"]) == 1

    lines = logged(capsys)
    assert [line["msg"] for line in lines] == ["ingestor starting", "ingestor failed"]
    assert lines[-1]["level"] == "fatal"
    assert lines[-1]["err"]["type"] == "OperationalError"
    # It gave back the signal handlers it took (here: pytest's Ctrl+C).
    assert {signum: signal.getsignal(signum) for signum in handlers} == handlers
