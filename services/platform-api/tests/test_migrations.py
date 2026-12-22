"""The migrations build the table store.py describes, in the API's own schema, as the
API's own role, and can be undone."""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from api_testing import as_role
from ingestor_testing import Database
from platform_api.cli import alembic_config, migrate
from platform_api.store import SCHEMA, metadata


def test_the_migrations_match_the_tables(api: Database) -> None:
    engine = create_engine(api.url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "include_schemas": True,
                    # The api schema only, without Alembic's own version table.
                    "include_name": lambda name, kind, _: (
                        name == SCHEMA if kind == "schema" else name != "alembic_version"
                    ),
                },
            )
            differences = compare_metadata(context, metadata)
    finally:
        engine.dispose()

    assert differences == []


def test_the_version_table_lives_in_the_api_schema(api: Database, database: Database) -> None:
    assert database.scalar("SELECT version_num FROM api.alembic_version") == "0001"
    assert database.scalar("SELECT version_num FROM detector.alembic_version") is not None


def test_the_migrations_can_be_undone_and_applied_again(api: Database, database: Database) -> None:
    command.downgrade(alembic_config(api.url), "base")
    assert database.scalar("SELECT to_regclass('api.users')::text") is None

    assert migrate(database.url, api.url) == "0001"
    assert database.scalar("SELECT to_regclass('api.users')::text") == "api.users"


def test_migrating_again_changes_nothing(database: Database) -> None:
    assert migrate(database.url, as_role(database.url)) == "0001"
    assert migrate(database.url, as_role(database.url)) == "0001"
