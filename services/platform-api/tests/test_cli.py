"""`platform-api migrate`, as Compose runs it: an exit code, and a JSON line saying why,
never with a password in it."""

import json
import socket
from typing import Any

import pytest

from api_testing import PASSWORD, ROLE, as_role
from ingestor_testing import Database
from platform_api.cli import main
from platform_api.config import Settings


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


def test_migrate_says_which_revision_and_hides_the_passwords(
    database: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ADMIN_DATABASE_URL", database.url)
    monkeypatch.setenv("DATABASE_URL", as_role(database.url))

    assert main(["migrate"]) == 0

    [line] = logged(capsys)
    assert (line["msg"], line["revision"], line["role"], line["service"]) == (
        "database migrated",
        "0001",
        ROLE,
        "platform-api",
    )
    assert PASSWORD not in json.dumps(line)
    assert "platform-test" not in json.dumps(line)


def test_settings_that_would_run_it_as_the_owner_stop_with_exit_code_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    owner = "postgresql+psycopg://platform:secret@127.0.0.1:5434/platform"
    monkeypatch.setenv("DATABASE_URL", owner)

    assert main(["migrate"]) == 2

    [line] = logged(capsys)
    assert (line["level"], line["msg"]) == ("fatal", "invalid settings")
    assert "not as platform-db's owner" in line["detail"]
    assert "secret" not in json.dumps(line)


def test_migrate_without_a_database_stops_with_exit_code_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    port = a_closed_port()
    monkeypatch.setenv(
        "ADMIN_DATABASE_URL", f"postgresql+psycopg://platform:secret@127.0.0.1:{port}/platform"
    )
    monkeypatch.setenv(
        "DATABASE_URL", f"postgresql+psycopg://platform_api:hidden@127.0.0.1:{port}/platform"
    )

    assert main(["migrate"]) == 1

    [line] = logged(capsys)
    assert line["msg"] == "database migration failed"
    assert "secret" not in json.dumps(line)
    assert "hidden" not in json.dumps(line)


def test_a_command_is_required() -> None:
    with pytest.raises(SystemExit) as stopped:
        main([])

    assert stopped.value.code == 2
