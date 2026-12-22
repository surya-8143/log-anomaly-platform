"""Sign-ins and their refresh tokens in api.refresh_tokens: each works once, a reused one
revokes its sign-in, two tabs at once revoke nothing, logout and a new password end it."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import Engine

from ingestor_testing import Database
from platform_api import sessions
from platform_api.sessions import Rotated
from platform_api.users import User, authenticate, seed_admin

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
WEEK = timedelta(days=7)
PASSWORD = "correct horse battery"


def admin(engine: Engine) -> User:
    seed_admin(engine, "admin", PASSWORD)
    user = authenticate(engine, "admin", PASSWORD)
    assert user is not None
    return user


def test_a_refresh_token_is_replaced_by_one_of_the_same_sign_in(engine: Engine) -> None:
    user = admin(engine)
    first = sessions.start(engine, user, NOW, WEEK)

    rotated = sessions.rotate(engine, first.token_id, NOW + timedelta(minutes=15), WEEK)

    assert isinstance(rotated, Rotated)
    assert rotated.user == user
    assert rotated.issued.family_id == first.family_id
    assert rotated.issued.token_id != first.token_id
    assert rotated.issued.expires_at == NOW + timedelta(minutes=15) + WEEK


def test_the_same_token_again_seconds_later_is_a_race_and_revokes_nothing(
    engine: Engine,
) -> None:
    first = sessions.start(engine, admin(engine), NOW, WEEK)
    rotated = sessions.rotate(engine, first.token_id, NOW, WEEK)
    assert isinstance(rotated, Rotated)

    assert sessions.rotate(engine, first.token_id, NOW + timedelta(seconds=9), WEEK) == "raced"

    assert isinstance(sessions.rotate(engine, rotated.issued.token_id, NOW, WEEK), Rotated)


def test_a_replaced_token_used_later_revokes_the_whole_sign_in(engine: Engine) -> None:
    first = sessions.start(engine, admin(engine), NOW, WEEK)
    rotated = sessions.rotate(engine, first.token_id, NOW, WEEK)
    assert isinstance(rotated, Rotated)

    assert sessions.rotate(engine, first.token_id, NOW + timedelta(seconds=10), WEEK) == "reused"

    assert sessions.rotate(engine, rotated.issued.token_id, NOW, WEEK) == "revoked"


def test_another_sign_in_of_the_same_user_is_left_alone(engine: Engine) -> None:
    user = admin(engine)
    laptop = sessions.start(engine, user, NOW, WEEK)
    phone = sessions.start(engine, user, NOW, WEEK)
    sessions.rotate(engine, laptop.token_id, NOW, WEEK)

    sessions.rotate(engine, laptop.token_id, NOW + timedelta(minutes=1), WEEK)  # reused

    assert isinstance(sessions.rotate(engine, phone.token_id, NOW, WEEK), Rotated)


def test_an_expired_or_unknown_token_is_refused(engine: Engine) -> None:
    first = sessions.start(engine, admin(engine), NOW, WEEK)

    assert sessions.rotate(engine, first.token_id, NOW + WEEK, WEEK) == "expired"
    assert sessions.rotate(engine, uuid4(), NOW, WEEK) == "unknown"


def test_logout_revokes_the_sign_in_and_only_it(engine: Engine) -> None:
    user = admin(engine)
    laptop = sessions.start(engine, user, NOW, WEEK)
    phone = sessions.start(engine, user, NOW, WEEK)

    sessions.end(engine, laptop.token_id, NOW)
    sessions.end(engine, laptop.token_id, NOW)  # twice: nothing more happens

    assert sessions.rotate(engine, laptop.token_id, NOW, WEEK) == "revoked"
    assert isinstance(sessions.rotate(engine, phone.token_id, NOW, WEEK), Rotated)


def test_a_new_admin_password_revokes_its_sign_ins(engine: Engine) -> None:
    signed_in = sessions.start(engine, admin(engine), NOW, WEEK)

    assert seed_admin(engine, "admin", PASSWORD) == "unchanged"
    assert isinstance(sessions.rotate(engine, signed_in.token_id, NOW, WEEK), Rotated)

    again = sessions.start(engine, admin(engine), NOW, WEEK)
    assert seed_admin(engine, "admin", "a brand new password") == "updated"
    assert sessions.rotate(engine, again.token_id, NOW, WEEK) == "revoked"


def test_rows_expired_for_a_day_are_deleted_at_the_next_sign_in(
    engine: Engine, api: Database
) -> None:
    user = admin(engine)
    sessions.start(engine, user, NOW - WEEK - timedelta(days=2), WEEK)  # expired 2 days ago
    kept = sessions.start(engine, user, NOW - WEEK, WEEK)  # expires now

    sessions.start(engine, user, NOW, WEEK)

    assert api.scalar("SELECT count(*) FROM api.refresh_tokens") == 2
    assert (
        api.scalar("SELECT count(*) FROM api.refresh_tokens WHERE token_id = :t", t=kept.token_id)
        == 1
    )
