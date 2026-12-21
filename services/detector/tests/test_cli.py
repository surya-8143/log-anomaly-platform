"""`detector migrate` and `detector run`, as Compose runs them: an exit code, and a JSON
line saying why."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest

from detector.cli import main
from detector.config import Settings
from detector_testing import Trained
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
        ("START_FROM", "middle", "START_FROM: Input should be 'latest' or 'earliest'"),
        ("BATCH_MESSAGES", "0", "BATCH_MESSAGES: Input should be greater than or equal to 1"),
        ("MODELS_FROM", "mlflow", "MODELS_FROM: Input should be 'registry' or 'folders'"),
        ("MODEL_CHECK_S", "0.5", "MODEL_CHECK_S: Input should be greater than or equal to 1"),
        ("REGISTRY_URL", "", "REGISTRY_URL: String should have at least 1 character"),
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
    assert (line["msg"], line["revision"], line["service"]) == ("database migrated", "0002",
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


def test_run_without_its_models_stops_with_exit_code_1(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name, value in {
        "DATABASE_URL": database.url,  # the models are loaded under the detector lock
        "MODELS_FROM": "folders",
        "TRACES_DIR": str(tmp_path / "shop_traces"),
        "WINDOWS_DIR": str(tmp_path / "shop_windows"),
        "HOST": "127.0.0.1",
        "METRICS_PORT": "0",
    }.items():
        monkeypatch.setenv(name, value)

    assert main(["run"]) == 1

    *_, line = logged(capsys)
    assert (line["level"], line["msg"]) == ("fatal", "models not loaded")
    assert line["err"]["message"].endswith("traces.json: missing")


def test_a_first_run_without_the_registry_stops_with_exit_code_1(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Nothing in the cache to fall back on (champion.py)."""
    for name, value in {
        "DATABASE_URL": database.url,
        "REGISTRY_URL": f"http://127.0.0.1:{a_closed_port()}",
        "MODEL_CACHE_DIR": str(tmp_path / "models"),
        "HOST": "127.0.0.1",
        "METRICS_PORT": "0",
    }.items():
        monkeypatch.setenv(name, value)

    assert main(["run"]) == 1

    *_, line = logged(capsys)
    assert (line["level"], line["msg"]) == ("fatal", "models not loaded")
    assert "ConnectError" in line["err"]["message"]


def test_run_without_a_database_stops_with_exit_code_1(
    trained: Trained, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"postgresql+psycopg://platform:secret@127.0.0.1:{a_closed_port()}/platform"
    for name, value in {
        "DATABASE_URL": url,
        "MODELS_FROM": "folders",
        "TRACES_DIR": str(trained.traces),
        "WINDOWS_DIR": str(trained.windows),
        "HOST": "127.0.0.1",
        "METRICS_PORT": "0",
    }.items():
        monkeypatch.setenv(name, value)

    assert main(["run"]) == 1

    *_, line = logged(capsys)
    assert (line["level"], line["msg"]) == ("fatal", "detector failed")
    assert "secret" not in capsys.readouterr().out + json.dumps(line)
