"""The migrations build the tables store.py describes, and can be undone."""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from ingestor_testing import Database
from log_ingestor.cli import alembic_config, migrate
from log_ingestor.store import metadata


def test_the_migrations_match_the_tables(database: Database) -> None:
    engine = create_engine(database.url)
    try:
        with engine.connect() as connection:
            differences = compare_metadata(MigrationContext.configure(connection), metadata)
    finally:
        engine.dispose()

    assert differences == []


def test_log_events_is_split_by_day(database: Database) -> None:
    assert database.scalar("SELECT pg_get_partkeydef('log_events'::regclass)") == 'RANGE ("time")'


def test_the_migrations_can_be_undone_and_applied_again(database: Database) -> None:
    command.downgrade(alembic_config(database.url), "base")
    assert database.scalar("SELECT to_regclass('log_events')::text") is None

    assert migrate(database.url) == "0001"
    assert database.scalar("SELECT to_regclass('log_events')::text") == "log_events"
