"""The dashboard's accounts in api.users, against real Postgres as the API's role: signing
in, the demo account that never signs in with a password, and the admin from .env."""

from collections.abc import Iterator
from unittest.mock import patch

import pytest
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from sqlalchemy import Engine, create_engine

from ingestor_testing import Database
from platform_api import passwords
from platform_api.users import DEMO, User, authenticate, seed_admin

PASSWORD = "correct horse battery"


@pytest.fixture
def engine(api: Database) -> Iterator[Engine]:
    engine = create_engine(api.url)
    yield engine
    engine.dispose()


def add_user(api: Database, username: str, password_hash: str | None, role: str) -> None:
    hashed = "NULL" if password_hash is None else f"'{password_hash}'"
    api.execute(
        "INSERT INTO api.users (username, password_hash, role)"  # noqa: S608 (the test's values)
        f" VALUES ('{username}', {hashed}, '{role}')"
    )


def stored_hash(api: Database, username: str) -> str | None:
    hashed: str | None = api.scalar(
        "SELECT password_hash FROM api.users WHERE username = :u", u=username
    )
    return hashed


def test_the_right_password_signs_in(api: Database, engine: Engine) -> None:
    add_user(api, "ada", passwords.hash_password(PASSWORD), "viewer")

    user = authenticate(engine, "ada", PASSWORD)

    assert isinstance(user, User)
    assert (user.username, user.role) == ("ada", "viewer")


def test_a_username_signs_in_in_any_case_and_with_spaces_around(
    api: Database, engine: Engine
) -> None:
    add_user(api, "ada", passwords.hash_password(PASSWORD), "viewer")

    assert authenticate(engine, "  Ada ", PASSWORD) is not None


@pytest.mark.parametrize(
    ("username", "password"),
    [
        ("ada", "correct horse batterY"),  # wrong password
        ("bob", PASSWORD),  # no such user
        (DEMO, ""),  # the demo account has no password
        (DEMO, PASSWORD),
        ("ada", PASSWORD + "x" * passwords.MAX_LENGTH),  # too long to hash
    ],
)
def test_anything_else_does_not(
    api: Database, engine: Engine, username: str, password: str
) -> None:
    add_user(api, "ada", passwords.hash_password(PASSWORD), "viewer")

    assert authenticate(engine, username, password) is None


def test_an_unknown_user_or_the_demo_account_costs_an_argon2_check_like_a_wrong_password(
    api: Database, engine: Engine
) -> None:
    add_user(api, "ada", passwords.hash_password(PASSWORD), "viewer")

    hasher = passwords._hasher
    for username in ("ada", "bob", DEMO):
        with (
            patch.object(hasher, "verify", wraps=hasher.verify) as verify,
            patch.object(
                hasher, "verify_and_update", wraps=hasher.verify_and_update
            ) as verify_and_update,
        ):
            authenticate(engine, username, "wrong password")
        assert verify.call_count + verify_and_update.call_count == 1, username


def test_signing_in_replaces_a_hash_made_with_weaker_settings(
    api: Database, engine: Engine
) -> None:
    weak = PasswordHash((Argon2Hasher(time_cost=1, memory_cost=1024, parallelism=1),))
    add_user(api, "ada", weak.hash(PASSWORD), "viewer")

    assert authenticate(engine, "ada", PASSWORD) is not None

    assert str(stored_hash(api, "ada")).startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert authenticate(engine, "ada", PASSWORD) is not None


def test_the_admin_is_created_from_its_settings(api: Database, engine: Engine) -> None:
    assert seed_admin(engine, "admin", PASSWORD) == "created"

    user = authenticate(engine, "admin", PASSWORD)
    assert user is not None
    assert user.role == "admin"


def test_the_same_password_again_rewrites_nothing(api: Database, engine: Engine) -> None:
    seed_admin(engine, "admin", PASSWORD)
    before = stored_hash(api, "admin")

    assert seed_admin(engine, "admin", PASSWORD) == "unchanged"
    assert stored_hash(api, "admin") == before


def test_a_new_password_replaces_the_old_one(api: Database, engine: Engine) -> None:
    seed_admin(engine, "admin", PASSWORD)

    assert seed_admin(engine, "admin", "a new password, longer") == "updated"

    assert authenticate(engine, "admin", PASSWORD) is None
    assert authenticate(engine, "admin", "a new password, longer") is not None


def test_a_viewer_of_that_name_becomes_the_admin(api: Database, engine: Engine) -> None:
    add_user(api, "ada", passwords.hash_password(PASSWORD), "viewer")

    assert seed_admin(engine, "ada", PASSWORD) == "updated"

    assert api.scalar("SELECT role FROM api.users WHERE username = 'ada'") == "admin"


def test_the_demo_account_cannot_be_the_admin(api: Database, engine: Engine) -> None:
    with pytest.raises(ValueError, match="demo"):
        seed_admin(engine, DEMO, PASSWORD)

    assert api.rows("SELECT role, password_hash FROM api.users WHERE username = 'demo'") == [
        {"role": "viewer", "password_hash": None}
    ]
