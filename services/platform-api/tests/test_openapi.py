"""The OpenAPI document kept in contracts/openapi.json (ADR 0060): made from the code
alone, written by `platform-api openapi`, checked by `platform-api openapi --check`."""

import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from api_testing import Logged
from platform_api import openapi
from platform_api.cli import main


@pytest.fixture(autouse=True)
def log_to_stdout_afterwards() -> Iterator[None]:
    """main() points the log at capsys's stream, which is closed after the test."""
    yield
    Logged.stop()


def lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_it_is_written_as_it_is_kept(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "openapi.json"

    assert main(["openapi", "--output", str(path)]) == 0

    raw = path.read_bytes()
    assert raw.endswith(b"}\n")
    assert b"\r\n" not in raw
    document = json.loads(raw)
    assert document["openapi"].startswith("3.")
    assert "/api/incidents/{incident_id}" in document["paths"]
    [line] = lines(capsys)
    assert line["msg"] == "openapi document written"
    assert line["path"] == path.as_posix()


def test_the_check_passes_on_the_document_the_code_makes(tmp_path: Path) -> None:
    path = tmp_path / "openapi.json"
    openapi.write(path)

    assert main(["openapi", "--check", "--output", str(path)]) == 0


@pytest.mark.parametrize("change", ["stale", "missing"])
def test_the_check_fails_on_any_other(
    change: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "openapi.json"
    if change == "stale":
        openapi.write(path)
        document = json.loads(path.read_text(encoding="utf-8"))
        del document["paths"]["/healthz"]
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    assert main(["openapi", "--check", "--output", str(path)]) == 1

    [line] = lines(capsys)
    assert line["level"] == "error"
    assert "run `task api:openapi`" in line["msg"]
    assert change != "stale" or "/healthz" not in path.read_text(encoding="utf-8")  # untouched


def test_it_comes_from_the_code_never_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task` puts .env into the environment: the laptop's settings must not reach the file,
    and settings the API would refuse must not stop the document being written or checked."""
    plain = openapi.render()
    for name, value in {
        "CORS_ORIGINS": "http://localhost:5173",
        "DEMO_ENABLED": "false",
        "JWT_SECRET": secrets.token_urlsafe(32),
        "REGISTRY_URL": "http://elsewhere:5000",
        "PORT": "9000",
    }.items():
        monkeypatch.setenv(name, value)
    assert openapi.render() == plain

    monkeypatch.setenv("CORS_ORIGINS", "*")  # refused by the settings
    monkeypatch.setenv("REQUESTS_PER_MINUTE", "many")
    assert openapi.render() == plain


def test_it_holds_no_setting() -> None:
    """Addresses, ports and the local database's password are the deployment's."""
    text = openapi.render()

    for value in ("127.0.0.1", "postgresql", "platform-api-local", "19092", "8151"):
        assert value not in text
