"""The command line as Compose runs it: `shop-orders migrate`, then `shop-orders serve`.

Each command ends with an exit code and says why in one JSON line. The happy path of
`serve` is covered by every HTTP test: `running_shop` binds the port the same way.
"""

import json
import socket
from typing import Any

import pytest

from orders_testing import Database
from shop_orders.cli import main
from shop_orders.config import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """No setting from the laptop's environment (such as a FAULT_TOKEN) leaks in."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def logged(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def a_closed_port() -> int:
    """A port where nothing listens: one that was just free."""
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port: int = probe.getsockname()[1]
    return port


def test_serve_fails_in_one_line_when_its_port_is_taken(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        monkeypatch.setenv("HOST", "127.0.0.1")
        monkeypatch.setenv("PORT", str(taken.getsockname()[1]))

        assert main(["serve"]) == 1

    lines = logged(capsys)
    # Not "orders started": it never started.
    assert [line["msg"] for line in lines] == ["orders starting", "orders failed to start"]
    assert lines[-1]["level"] == "fatal"
    assert lines[-1]["err"]["type"] == "OSError"


def test_migrate_brings_the_database_up_to_date(
    database: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", database.url)

    assert main(["migrate"]) == 0

    line = logged(capsys)[-1]
    assert line["msg"] == "database migrated"
    assert line["revision"] == "0001"
    assert ":***@" in line["database"]  # the password stays out of the log


def test_migrate_fails_in_one_line_without_a_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"postgresql+psycopg://orders:s3cret@127.0.0.1:{a_closed_port()}/orders"
    monkeypatch.setenv("DATABASE_URL", url)

    assert main(["migrate"]) == 1

    out = capsys.readouterr().out
    line = json.loads(out.splitlines()[-1])
    assert line["level"] == "fatal"
    assert line["msg"] == "database migration failed"
    assert "s3cret" not in out
