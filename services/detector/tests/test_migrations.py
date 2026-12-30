"""The migrations build the tables store.py describes, in their own schema beside
log-ingestor's and chaos-controller's, and can be undone."""

from __future__ import annotations

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from chaos_controller.cli import migrate as migrate_chaos
from detector.cli import alembic_config, migrate
from detector.store import SCHEMA, metadata
from ingestor_testing import Database


def test_the_migrations_match_the_tables(database: Database) -> None:
    engine = create_engine(database.url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "include_schemas": True,
                    # The detector schema only, without Alembic's own version table.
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
    assert migrate_chaos(database.url) == "0002"

    assert database.scalar("SELECT version_num FROM detector.alembic_version") == "0006"
    assert database.scalar("SELECT version_num FROM chaos.alembic_version") == "0002"
    assert database.scalar("SELECT version_num FROM public.alembic_version") == "0003"
    for table in (
        "detector.window_scores",
        "detector.anomalies",
        "detector.model_events",
        "detector.training_windows",
        "detector.training_traces",
        "detector.shadow_minutes",
        "detector.retrainings",
        "chaos.faults",
    ):
        assert database.scalar(f"SELECT to_regclass('{table}')::text") == table
    assert database.scalar("SELECT to_regclass('public.log_events')::text") == "log_events"


def test_the_migrations_can_be_undone_and_applied_again(database: Database) -> None:
    command.downgrade(alembic_config(database.url), "base")
    assert database.scalar("SELECT to_regclass('detector.anomalies')::text") is None
    assert database.scalar("SELECT to_regclass('detector.window_scores')::text") is None
    assert database.scalar("SELECT to_regclass('detector.model_events')::text") is None
    assert database.scalar("SELECT to_regclass('detector.training_windows')::text") is None
    assert database.scalar("SELECT to_regclass('detector.training_traces')::text") is None
    assert database.scalar("SELECT to_regclass('detector.shadow_minutes')::text") is None

    assert migrate(database.url) == "0006"
    assert database.scalar("SELECT to_regclass('detector.anomalies')::text") == (
        "detector.anomalies"
    )


def test_migrating_again_changes_nothing(database: Database) -> None:
    assert migrate(database.url) == "0006"
    assert migrate(database.url) == "0006"


def test_going_back_before_0005_keeps_the_events_that_were_known_then(database: Database) -> None:
    config = alembic_config(database.url)
    for kind in ("loaded", "promoted", "swapped", "shadow"):
        database.execute(
            "INSERT INTO detector.model_events (at, model, kind)"  # noqa: S608 (the test's names)
            f" VALUES (now(), 'shop_windows', '{kind}')"
        )

    command.downgrade(config, "0004")

    kinds = "SELECT array_agg(kind ORDER BY event_id) FROM detector.model_events"
    assert database.scalar(kinds) == ["loaded", "swapped"]
    command.upgrade(config, "head")
    assert database.scalar(kinds) == ["loaded", "swapped"]


def test_anomalies_stored_before_0002_count_as_not_sent_yet(
    database: Database,
) -> None:
    config = alembic_config(database.url)
    command.downgrade(config, "0001")
    database.execute(
        "INSERT INTO detector.anomalies (anomaly_id, kind, detected_at, start_at, end_at,"
        " services, lines, errors, unseen, model)"
        " VALUES (repeat('a', 32), 'window', now(), now(), now(), '{shop-orders}', 0, 0,"
        " '[]', 'shop_windows')"
    )

    command.upgrade(config, "head")

    assert (
        database.scalar("SELECT count(*) FROM detector.anomalies WHERE published_at IS NULL") == 1
    )
