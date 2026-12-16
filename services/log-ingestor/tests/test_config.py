"""Settings from environment variables, with defaults for the laptop."""

import pytest
from pydantic import ValidationError

from log_ingestor.config import Settings


def test_the_defaults_reach_the_pipeline_from_the_laptop(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)

    settings = Settings()

    assert settings.kafka_brokers == "127.0.0.1:19092"
    assert settings.raw_topic == "logs.raw"
    assert settings.parsed_topic == "logs.parsed"
    assert settings.database_url.endswith("@127.0.0.1:5434/platform")
    assert settings.retention_days == 7


def test_the_database_password_is_hidden_in_logs() -> None:
    settings = Settings(database_url="postgresql+psycopg://platform:secret@db:5432/platform")

    assert settings.database_for_logs == "postgresql+psycopg://platform:***@db:5432/platform"


@pytest.mark.parametrize(
    "url", ["postgresql://platform@db/platform", "sqlite:///logs.db", "not a url"]
)
def test_only_postgres_with_psycopg_3(url: str) -> None:
    with pytest.raises(ValidationError, match="database_url"):
        Settings(database_url=url)


@pytest.mark.parametrize("days", ["0", "-1", "3651", "a week"])
def test_at_least_one_day_is_kept(monkeypatch: pytest.MonkeyPatch, days: str) -> None:
    monkeypatch.setenv("RETENTION_DAYS", days)

    with pytest.raises(ValidationError, match="retention_days"):
        Settings()
