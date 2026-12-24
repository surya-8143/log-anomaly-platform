"""`platform-api migrate`, as Compose runs it: an exit code, and a JSON line saying why,
never with a password in it."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, text

from api_testing import JWT_SECRET, PASSWORD, ROLE, Logged, as_role
from ingestor_testing import Database, wait_until
from platform_api.access import alone, check_not_owner
from platform_api.cli import build_server, main
from platform_api.config import Settings

ADMIN_PASSWORD = "a long admin password"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """No setting from the laptop's environment leaks in."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture(autouse=True)
def log_to_stdout_afterwards() -> Iterator[None]:
    """main() points the log at capsys's stream, which is closed after the test."""
    yield
    Logged.stop()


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

    line, admin = logged(capsys)
    assert (line["msg"], line["revision"], line["role"], line["service"]) == (
        "database migrated",
        "0004",
        ROLE,
        "platform-api",
    )
    assert (admin["level"], admin["msg"]) == ("warn", "no admin account set up")
    assert "API_ADMIN_PASSWORD" in admin["hint"]
    assert PASSWORD not in json.dumps(line)
    assert "platform-test" not in json.dumps(line)


def test_migrate_creates_the_admin_account_then_leaves_it(
    database: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ADMIN_DATABASE_URL", database.url)
    monkeypatch.setenv("DATABASE_URL", as_role(database.url))
    monkeypatch.setenv("API_ADMIN_USERNAME", "ada")
    monkeypatch.setenv("API_ADMIN_PASSWORD", ADMIN_PASSWORD)

    assert main(["migrate"]) == 0
    assert main(["migrate"]) == 0

    lines = logged(capsys)
    assert [(line["msg"], line.get("username")) for line in lines[1::2]] == [
        ("admin account created", "ada"),
        ("admin account unchanged", "ada"),
    ]
    assert ADMIN_PASSWORD not in json.dumps(lines)
    assert database.scalar("SELECT role FROM api.users WHERE username = 'ada'") == "admin"


def three_at_once(database: Database) -> list[subprocess.Popen[bytes]]:
    """As when Kubernetes starts three copies of the API at the same moment (ADR 0089)."""
    env = os.environ | {
        "ADMIN_DATABASE_URL": database.url,
        "DATABASE_URL": as_role(database.url),
        "API_ADMIN_PASSWORD": ADMIN_PASSWORD,
    }
    command = [sys.executable, "-m", "platform_api", "migrate"]
    return [subprocess.Popen(command, env=env, stdout=subprocess.PIPE) for _ in range(3)]  # noqa: S603


def last_words(processes: list[subprocess.Popen[bytes]]) -> list[tuple[int, str]]:
    told = [json.loads(one.communicate(timeout=60)[0].splitlines()[-1])["msg"] for one in processes]
    return sorted(zip([one.returncode for one in processes], told, strict=True))


def waiting(database: Database) -> tuple[int, int]:
    """How many wait for another migrate, and how many for a table."""
    count = "SELECT count(*) FROM pg_locks WHERE NOT granted AND locktype = "
    return database.scalar(count + "'advisory'"), database.scalar(count + "'relation'")


ONE_AFTER_THE_OTHER = [
    (0, "admin account created"),
    (0, "admin account unchanged"),
    (0, "admin account unchanged"),
]


def test_nothing_is_made_while_another_migrate_runs(database: Database) -> None:
    with alone(database.url):
        three = three_at_once(database)
        wait_until(lambda: waiting(database) == (3, 0), timeout_s=30)
        assert database.scalar("SELECT to_regnamespace('api')::text") is None
    assert last_words(three) == ONE_AFTER_THE_OTHER


def test_the_next_migrate_waits_until_the_admin_account_is_made(
    api: Database, database: Database
) -> None:
    engine = create_engine(database.url)
    with engine.begin() as connection:  # the first one stops where it makes the account
        connection.execute(text("LOCK TABLE api.users"))
        three = three_at_once(database)
        wait_until(lambda: waiting(database) == (2, 1), timeout_s=30)
    engine.dispose()
    assert last_words(three) == ONE_AFTER_THE_OTHER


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


def test_a_short_admin_password_stops_with_exit_code_2_and_is_never_shown(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("API_ADMIN_PASSWORD", "hush-hush")

    assert main(["migrate"]) == 2

    [line] = logged(capsys)
    assert line["detail"] == "API_ADMIN_PASSWORD: Value error, must be at least 12 characters"
    assert "hush-hush" not in json.dumps(line)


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


def test_serve_without_a_jwt_secret_stops_with_exit_code_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["serve"]) == 2

    [line] = logged(capsys)
    assert (line["msg"], line["detail"]) == (
        "invalid settings",
        "JWT_SECRET: not set (put it in .env, ADR 0049)",
    )


def test_the_server_answers_on_its_port(api: Database, database: Database) -> None:
    settings = Settings(
        database_url=as_role(database.url),
        admin_database_url=database.url,
        jwt_secret=SecretStr(JWT_SECRET),
        port=a_closed_port(),
        # The live feed as serve starts it, but never at a Redpanda this machine runs.
        kafka_brokers=f"127.0.0.1:{a_closed_port()}",
    )
    server = build_server(settings)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{settings.port}"
        deadline = time.monotonic() + 20
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        with httpx.Client(base_url=url, trust_env=False, timeout=10) as client:
            assert client.get("/healthz").json() == {"status": "ok"}
            assert client.post("/api/auth/demo").json()["user"]["role"] == "viewer"
            assert "server" not in client.get("/healthz").headers
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_serve_refuses_to_run_as_the_databases_owner(
    database: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", database.url)  # the container's superuser and owner
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)

    assert main(["serve"]) == 2

    [line] = logged(capsys)
    assert (line["msg"], line["detail"]) == (
        "invalid settings",
        "DATABASE_URL logs in as a superuser: use the API's own role",
    )


def test_the_apis_own_role_is_neither_superuser_nor_owner(api: Database) -> None:
    assert check_not_owner(api.url) is None


def test_serve_without_a_database_stops_with_exit_code_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    port = a_closed_port()
    monkeypatch.setenv(
        "DATABASE_URL", f"postgresql+psycopg://platform_api:hidden@127.0.0.1:{port}/platform"
    )
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)

    assert main(["serve"]) == 1

    [line] = logged(capsys)
    assert line["msg"] == "database not reachable"
    assert "hidden" not in json.dumps(line)
