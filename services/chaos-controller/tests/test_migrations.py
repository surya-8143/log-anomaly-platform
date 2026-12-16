"""The migrations build the tables store.py describes, in their own schema beside
log-ingestor's, and can be undone."""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from chaos_controller.cli import alembic_config, migrate
from chaos_controller.store import SCHEMA, metadata
from chaos_testing import Database
from log_ingestor.cli import migrate as migrate_log_ingestor


def test_the_migrations_match_the_tables(database: Database) -> None:
    engine = create_engine(database.url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "include_schemas": True,
                    # The chaos schema only, without Alembic's own version table.
                    "include_name": lambda name, kind, _: (
                        name == SCHEMA if kind == "schema" else name != "alembic_version"
                    ),
                },
            )
            differences = compare_metadata(context, metadata)
    finally:
        engine.dispose()

    assert differences == []


def test_the_chaos_schema_and_log_ingestors_tables_live_side_by_side(database: Database) -> None:
    assert migrate_log_ingestor(database.url) == "0001"

    assert database.scalar("SELECT version_num FROM chaos.alembic_version") == "0002"
    assert database.scalar("SELECT version_num FROM public.alembic_version") == "0001"
    assert database.scalar("SELECT to_regclass('chaos.faults')::text") == "chaos.faults"
    assert database.scalar("SELECT to_regclass('chaos.campaigns')::text") == "chaos.campaigns"
    assert database.scalar("SELECT to_regclass('public.log_events')::text") == "log_events"


def test_the_migrations_can_be_undone_and_applied_again(database: Database) -> None:
    command.downgrade(alembic_config(database.url), "base")
    assert database.scalar("SELECT to_regclass('chaos.faults')::text") is None
    assert database.scalar("SELECT to_regclass('chaos.campaigns')::text") is None

    assert migrate(database.url) == "0002"
    assert database.scalar("SELECT to_regclass('chaos.faults')::text") == "chaos.faults"
    assert database.scalar("SELECT to_regclass('chaos.campaigns')::text") == "chaos.campaigns"
