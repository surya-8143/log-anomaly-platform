"""The API's role (access.py, ADR 0047): it reads every other service's table, also one
added later, and can change none of them; it owns its schema and nothing else."""

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError

from api_testing import ROLE, as_role
from ingestor_testing import Database
from platform_api.cli import migrate

INSUFFICIENT_PRIVILEGE = "42501"  # Postgres's SQLSTATE for "permission denied", "must be owner"

OTHERS = [
    "public.log_events",
    "public.log_counts",
    "public.log_templates",
    "public.parser_state",
    "detector.window_scores",
    "detector.anomalies",
    "detector.model_events",
    "detector.training_windows",
    "detector.training_traces",
    "detector.shadow_minutes",
    "incidents.incidents",
    "incidents.incident_anomalies",
    "incidents.incident_events",
    "chaos.faults",
    "chaos.campaigns",
]


@pytest.mark.parametrize("table", OTHERS)
def test_it_reads_every_other_services_table(api: Database, table: str) -> None:
    assert api.scalar(f"SELECT count(*) FROM {table}") == 0  # noqa: S608 (the test's names)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO detector.anomalies (anomaly_id) VALUES ('x')",
        "UPDATE incidents.incidents SET status = 'resolved'",
        "DELETE FROM chaos.faults",
        "DELETE FROM public.log_events",
        "TRUNCATE public.log_templates",
        "ALTER TABLE detector.window_scores ADD COLUMN x integer",
        "DROP TABLE chaos.campaigns",
        "CREATE TABLE public.mine (x integer)",
        "CREATE TABLE detector.mine (x integer)",
        "CREATE SCHEMA mine",
    ],
)
def test_it_changes_nothing_outside_its_schema(api: Database, statement: str) -> None:
    with pytest.raises(DBAPIError) as refused:
        api.execute(statement)

    assert getattr(refused.value.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE


def test_it_writes_its_own_tables(api: Database) -> None:
    api.execute(
        "INSERT INTO api.users (username, password_hash, role) VALUES ('ada', 'x', 'admin')"
    )

    assert api.scalar("SELECT role FROM api.users WHERE username = 'ada'") == "admin"


def test_a_table_another_service_adds_later_is_readable_and_nothing_more(
    api: Database, database: Database
) -> None:
    database.execute("CREATE TABLE detector.later (x integer)")
    try:
        database.execute("INSERT INTO detector.later VALUES (1)")

        assert api.scalar("SELECT x FROM detector.later") == 1
        with pytest.raises(DBAPIError) as refused:
            api.execute("DELETE FROM detector.later")
        assert getattr(refused.value.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE
    finally:
        database.execute("DROP TABLE detector.later")


def test_the_role_may_log_in_and_nothing_more(api: Database, database: Database) -> None:
    sql = (
        "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls"
        " FROM pg_roles WHERE rolname = :role"
    )

    assert database.rows(sql, role=ROLE) == [
        {
            "rolcanlogin": True,
            "rolsuper": False,
            "rolcreatedb": False,
            "rolcreaterole": False,
            "rolreplication": False,
            "rolbypassrls": False,
        }
    ]


def test_it_owns_its_schema_and_its_tables_and_nothing_else(
    api: Database, database: Database
) -> None:
    owned = database.rows(
        "SELECT schemaname, tablename FROM pg_tables WHERE tableowner = :role ORDER BY 1, 2",
        role=ROLE,
    )

    assert owned == [
        {"schemaname": "api", "tablename": "alembic_version"},
        {"schemaname": "api", "tablename": "chaos_starts"},
        {"schemaname": "api", "tablename": "refresh_tokens"},
        {"schemaname": "api", "tablename": "retraining_requests"},
        {"schemaname": "api", "tablename": "users"},
    ]
    owner = "SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname = 'api'"
    assert database.scalar(owner) == ROLE


def test_migrate_sets_the_password_it_is_given(database: Database) -> None:
    migrate(database.url, as_role(database.url, "the-first-one"))
    migrate(database.url, as_role(database.url, "the-second-one"))

    assert Database(as_role(database.url, "the-second-one")).scalar("SELECT current_user") == ROLE
    with pytest.raises(OperationalError, match="password authentication failed"):
        Database(as_role(database.url, "the-first-one")).scalar("SELECT 1")


def test_a_password_with_quotes_and_percent_signs_is_set_as_it_is(database: Database) -> None:
    password = 'it\'s 100% "quoted"; DROP ROLE x; --'

    migrate(database.url, as_role(database.url, password))

    assert Database(as_role(database.url, password)).scalar("SELECT current_user") == ROLE
