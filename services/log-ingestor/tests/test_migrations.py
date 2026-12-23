"""The migrations build the tables store.py describes, and can be undone."""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text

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

    assert migrate(database.url) == "0003"
    assert database.scalar("SELECT to_regclass('log_events')::text") == "log_events"


SEARCH = "to_tsvector('simple'::regconfig, message) @@ websearch_to_tsquery('simple', :q)"


def _later_partitions_indexes(database: Database) -> list[str]:
    """The index definitions of a partition made after the migrations."""
    database.execute(
        "CREATE TABLE log_events_20991231 PARTITION OF log_events"
        " FOR VALUES FROM ('2099-12-31') TO ('2100-01-01')"
    )
    try:
        rows = database.rows(
            "SELECT indexdef FROM pg_indexes WHERE tablename = 'log_events_20991231'"
        )
    finally:
        database.execute("DROP TABLE log_events_20991231")
    return [row["indexdef"] for row in rows]


def test_every_partition_has_the_search_index_the_ones_made_later_too(
    database: Database,
) -> None:
    [index] = [found for found in _later_partitions_indexes(database) if "to_tsvector" in found]
    assert "USING gin (to_tsvector('simple'::regconfig, message))" in index


def test_every_partition_has_the_index_of_error_lines_the_ones_made_later_too(
    database: Database,
) -> None:
    [index] = [found for found in _later_partitions_indexes(database) if "WHERE ((sev" in found]
    assert '(service, "time")' in index
    assert "'error'" in index
    assert "'fatal'" in index


def test_a_search_written_like_the_apis_uses_the_index(database: Database) -> None:
    database.execute(
        "CREATE TABLE log_events_20991231 PARTITION OF log_events"
        " FOR VALUES FROM ('2099-12-31') TO ('2100-01-01')"
    )
    try:
        engine = create_engine(database.url)
        try:
            with engine.begin() as connection:
                connection.execute(text("SET LOCAL enable_seqscan = off"))
                plan = "\n".join(
                    row[0]
                    for row in connection.execute(
                        text(f"EXPLAIN SELECT * FROM log_events WHERE {SEARCH}"),  # noqa: S608 (constants)
                        {"q": "declined"},
                    )
                )
        finally:
            engine.dispose()
    finally:
        database.execute("DROP TABLE log_events_20991231")

    assert "log_events_20991231_to_tsvector_idx" in plan or "message_search" in plan, plan


@pytest.mark.parametrize(
    ("message", "typed", "found"),
    [
        ("payment declined for order ord-7f3a", "declined", True),
        ("payment declined for order ord-7f3a", "ord-7f3a", True),
        ("payment declined for order ord-7f3a", "Declined", True),  # any case
        ("payment declined for order ord-7f3a", '"order ord-7f3a"', True),  # a phrase
        ("payment declined for order ord-7f3a", "declined -order", False),  # not "order"
        ("payment declined for order ord-7f3a", "decline", False),  # no stemming
        ("db timeout after 5000 ms", "timeout OR refused", True),
        ("db timeout after 5000 ms", "((", False),  # nonsense is no error
    ],
)
def test_what_a_search_finds(database: Database, message: str, typed: str, found: bool) -> None:
    matches = database.scalar(f"SELECT {SEARCH.replace('message', ':m')}", m=message, q=typed)

    assert matches is found


def test_the_migration_gathers_the_statistics_that_searches_plan_with(
    database: Database,
) -> None:
    database.execute(
        "CREATE TABLE log_events_20991231 PARTITION OF log_events"
        " FOR VALUES FROM ('2099-12-31') TO ('2100-01-01')"
    )
    try:
        database.execute(
            "INSERT INTO log_events (time, event_id, service, template_id, message, attributes)"
            " SELECT timestamp '2099-12-31' + n * interval '1 s', md5(n::text), 'shop-orders',"
            " 1, 'order ' || n || ' completed', '{}' FROM generate_series(1, 200) AS n"
        )
        command.downgrade(alembic_config(database.url), "0001")
        migrate(database.url)

        words = database.scalar(
            "SELECT count(*) FROM pg_stats WHERE tablename = 'log_events_20991231_to_tsvector_idx'"
        )
    finally:
        database.execute("DROP TABLE log_events_20991231")

    assert words == 1
