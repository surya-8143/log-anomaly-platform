"""The migrations build the tables store.py describes, in their own schema beside the
other services' tables, and can be undone."""

from __future__ import annotations

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from correlator.cli import alembic_config, migrate
from correlator.store import SCHEMA, metadata
from detector.cli import migrate as migrate_detector
from ingestor_testing import Database

TABLES = ("incidents.incidents", "incidents.incident_anomalies", "incidents.incident_events")


def test_the_migrations_match_the_tables(database: Database) -> None:
    engine = create_engine(database.url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "include_schemas": True,
                    # The incidents schema only, without Alembic's own version table.
                    "include_name": lambda name, kind, _: (
                        name == SCHEMA if kind == "schema" else name != "alembic_version"
                    ),
                },
            )
            differences = compare_metadata(context, metadata)
    finally:
        engine.dispose()

    assert differences == []


def test_the_schema_lives_beside_the_other_services_tables(database: Database) -> None:
    assert migrate_detector(database.url) == "0002"

    assert database.scalar("SELECT version_num FROM incidents.alembic_version") == "0001"
    assert database.scalar("SELECT version_num FROM detector.alembic_version") == "0002"
    assert database.scalar("SELECT version_num FROM public.alembic_version") == "0001"
    for table in (*TABLES, "detector.anomalies"):
        assert database.scalar(f"SELECT to_regclass('{table}')::text") == table


def test_the_migrations_can_be_undone_and_applied_again(database: Database) -> None:
    command.downgrade(alembic_config(database.url), "base")
    for table in TABLES:
        assert database.scalar(f"SELECT to_regclass('{table}')::text") is None

    assert migrate(database.url) == "0001"
    for table in TABLES:
        assert database.scalar(f"SELECT to_regclass('{table}')::text") == table


def test_migrating_again_changes_nothing(database: Database) -> None:
    assert migrate(database.url) == "0001"
    assert migrate(database.url) == "0001"
