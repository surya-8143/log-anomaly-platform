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
    assert migrate_detector(database.url) == "0003"

    assert database.scalar("SELECT version_num FROM incidents.alembic_version") == "0003"
    assert database.scalar("SELECT version_num FROM detector.alembic_version") == "0003"
    assert database.scalar("SELECT version_num FROM public.alembic_version") == "0002"
    for table in (*TABLES, "detector.anomalies"):
        assert database.scalar(f"SELECT to_regclass('{table}')::text") == table


def test_the_migrations_can_be_undone_and_applied_again(database: Database) -> None:
    command.downgrade(alembic_config(database.url), "base")
    for table in TABLES:
        assert database.scalar(f"SELECT to_regclass('{table}')::text") is None

    assert migrate(database.url) == "0003"
    for table in TABLES:
        assert database.scalar(f"SELECT to_regclass('{table}')::text") == table


def test_migrating_again_changes_nothing(database: Database) -> None:
    assert migrate(database.url) == "0003"
    assert migrate(database.url) == "0003"


def test_events_stored_before_0002_wait_in_the_outbox(database: Database) -> None:
    config = alembic_config(database.url)
    command.downgrade(config, "0001")
    database.execute(
        "INSERT INTO incidents.incidents (incident_id, status, severity, started_at,"
        " last_end_at, detected_at, opened_at, services, silent_services, error_services,"
        " windows, traces, unseen, sample_traces) VALUES (repeat('a', 32), 'open', 'minor',"
        " now(), now(), now(), now(), '{shop-orders}', '{}', '{}', 1, 0, '[]', '{}')"
    )
    database.execute(
        "INSERT INTO incidents.incident_events (incident_id, kind, severity, at)"
        " VALUES (repeat('a', 32), 'opened', 'minor', now())"
    )

    command.upgrade(config, "head")

    assert (
        database.scalar("SELECT count(*) FROM incidents.incident_events WHERE notified_at IS NULL")
        == 1
    )


def test_events_stored_before_0003_are_history_never_sent_live(database: Database) -> None:
    config = alembic_config(database.url)
    command.downgrade(config, "0002")
    database.execute(
        "INSERT INTO incidents.incidents (incident_id, status, severity, started_at,"
        " last_end_at, detected_at, opened_at, services, silent_services, error_services,"
        " windows, traces, unseen, sample_traces) VALUES (repeat('a', 32), 'open', 'minor',"
        " now(), now(), now(), now(), '{shop-orders}', '{}', '{}', 1, 0, '[]', '{}')"
    )
    database.execute(
        "INSERT INTO incidents.incident_events (incident_id, kind, severity, at)"
        " VALUES (repeat('a', 32), 'opened', 'minor', now())"
    )

    command.upgrade(config, "head")

    assert database.rows(
        "SELECT published_at IS NOT NULL AS handled, notified_at IS NULL AS for_discord"
        " FROM incidents.incident_events"
    ) == [{"handled": True, "for_discord": True}]  # Discord still sends it (ADR 0042)
