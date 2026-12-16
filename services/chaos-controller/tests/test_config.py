"""Settings from environment variables, with defaults for the laptop."""

import pytest
from pydantic import ValidationError

from chaos_controller.config import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def test_the_defaults_reach_the_shop_from_the_laptop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAULT_TOKEN", "x" * 16)

    settings = Settings()  # type: ignore[call-arg]  # read from the environment

    assert settings.toxiproxy_url == "http://127.0.0.1:8474"
    assert settings.orders_url == "http://127.0.0.1:8101"
    assert settings.compose_project == "log-anomaly-platform"
    assert settings.database_url.endswith("@127.0.0.1:5434/platform")
    assert settings.port == 8120


@pytest.mark.parametrize("token", [None, "", "too-short"])
def test_the_fault_token_is_needed(monkeypatch: pytest.MonkeyPatch, token: str | None) -> None:
    if token is not None:
        monkeypatch.setenv("FAULT_TOKEN", token)

    with pytest.raises(ValidationError, match="fault_token"):
        Settings()  # type: ignore[call-arg]  # read from the environment


def test_the_token_never_shows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAULT_TOKEN", "secret-secret-secret")

    assert "secret-secret-secret" not in repr(Settings())  # type: ignore[call-arg]
