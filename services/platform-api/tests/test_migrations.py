"""The migrations build the tables store.py describes, in the API's own schema, as the
API's own role, and can be undone."""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from api_testing import as_role
from ingestor_testing import Database
from platform_api.cli import alembic_config, migrate
from platform_api.store import SCHEMA, metadata

HEAD = "0003"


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
    assert database.scalar("SELECT version_num FROM api.alembic_version") == HEAD
    assert database.scalar("SELECT version_num FROM detector.alembic_version") is not None


def test_the_migrations_can_be_undone_and_applied_again(api: Database, database: Database) -> None:
    command.downgrade(alembic_config(api.url), "base")
    assert database.scalar("SELECT to_regclass('api.users')::text") is None
    assert database.scalar("SELECT to_regclass('api.refresh_tokens')::text") is None

    assert migrate(database.url, api.url) == HEAD
    assert database.scalar("SELECT to_regclass('api.users')::text") == "api.users"


def test_migrating_again_changes_nothing(database: Database) -> None:
    assert migrate(database.url, as_role(database.url)) == HEAD
    assert migrate(database.url, as_role(database.url)) == HEAD
    assert database.scalar("SELECT count(*) FROM api.users") == 1  # the demo account


def test_the_demo_account_is_a_viewer_with_no_password(api: Database) -> None:
    assert api.rows("SELECT username, password_hash, role FROM api.users") == [
        {"username": "demo", "password_hash": None, "role": "viewer"}
    ]


def test_only_a_viewer_may_have_no_password(api: Database) -> None:
    with pytest.raises(IntegrityError, match="ck_users_password"):
        api.execute(
            "INSERT INTO api.users (username, password_hash, role) VALUES ('ada', NULL, 'admin')"
        )


def test_a_user_already_named_demo_becomes_the_demo_account(api: Database) -> None:
    command.downgrade(alembic_config(api.url), "0001")
    assert api.scalar("SELECT count(*) FROM api.users") == 0
    api.execute(
        "INSERT INTO api.users (username, password_hash, role) VALUES ('demo', 'x', 'admin')"
    )

    command.upgrade(alembic_config(api.url), "head")

    assert api.rows("SELECT password_hash, role FROM api.users WHERE username = 'demo'") == [
        {"password_hash": None, "role": "viewer"}
    ]


def test_deleting_a_user_deletes_their_refresh_tokens(api: Database) -> None:
    api.execute(
        "INSERT INTO api.refresh_tokens (token_id, family_id, user_id, issued_at, expires_at)"
        " SELECT gen_random_uuid(), gen_random_uuid(), user_id, now(), now() + interval '1 day'"
        " FROM api.users WHERE username = 'demo'"
    )

    api.execute("DELETE FROM api.users WHERE username = 'demo'")

    assert api.scalar("SELECT count(*) FROM api.refresh_tokens") == 0
