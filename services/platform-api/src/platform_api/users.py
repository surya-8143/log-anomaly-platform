"""The dashboard's accounts, in api.users (ADR 0048).

- **The admin account** comes from .env: `platform-api migrate` creates it, or makes it
  match API_ADMIN_USERNAME and API_ADMIN_PASSWORD again (`seed_admin`).
- **The demo account**, `demo`, is a viewer with no password (migration 0002): it never
  signs in with one. The dashboard's "Try the demo" button gets its tokens (task 6.2).
- Usernames are lower case: "Ada" signs in as "ada".
"""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Engine, func, insert, select, update

from platform_api import passwords
from platform_api.store import refresh_tokens, users

Role = Literal["admin", "viewer"]
Seeded = Literal["created", "updated", "unchanged"]

DEMO = "demo"


@dataclass(frozen=True)
class User:
    user_id: int
    username: str
    role: Role


def normalized(username: str) -> str:
    return username.strip().lower()


def authenticate(engine: Engine, username: str, password: str) -> User | None:
    """The user whose username and password these are, or None.

    An unknown username and the demo account cost one argon2 check too, so all three
    failures take as long. A hash made with weaker settings is replaced on success.
    """
    if len(password) > passwords.MAX_LENGTH:
        return None
    with engine.begin() as connection:
        row = connection.execute(
            select(users.c.user_id, users.c.username, users.c.role, users.c.password_hash).where(
                users.c.username == normalized(username)
            )
        ).one_or_none()
        valid, new_hash = passwords.check(password, None if row is None else row.password_hash)
        if row is None or not valid:
            return None
        if new_hash is not None:
            connection.execute(
                update(users).where(users.c.user_id == row.user_id).values(password_hash=new_hash)
            )
        return User(row.user_id, row.username, row.role)


def demo_account(engine: Engine) -> User | None:
    """The demo viewer (migration 0002), as long as it is a viewer with no password."""
    with engine.connect() as connection:
        row = connection.execute(
            select(users.c.user_id, users.c.username, users.c.role).where(
                users.c.username == DEMO,
                users.c.role == "viewer",
                users.c.password_hash.is_(None),
            )
        ).one_or_none()
    return None if row is None else User(row.user_id, row.username, row.role)


def seed_admin(engine: Engine, username: str, password: str) -> Seeded:
    """Creates the admin account, or makes it match: role admin, this password.

    A password that still matches keeps its hash, so a restart rewrites nothing. A user
    of that name who was a viewer becomes the admin. A new password revokes the account's
    sign-ins (their refresh tokens, ADR 0049).
    """
    if username == DEMO:
        raise ValueError("the demo account cannot be the admin")
    with engine.begin() as connection:
        row = connection.execute(
            select(users.c.user_id, users.c.role, users.c.password_hash)
            .where(users.c.username == username)
            .with_for_update()
        ).one_or_none()
        if row is None:
            connection.execute(
                insert(users).values(
                    username=username, password_hash=passwords.hash_password(password), role="admin"
                )
            )
            return "created"
        valid, new_hash = passwords.check(password, row.password_hash)
        if valid and new_hash is None and row.role == "admin":
            return "unchanged"
        if new_hash is None:
            new_hash = row.password_hash if valid else passwords.hash_password(password)
        connection.execute(
            update(users)
            .where(users.c.username == username)
            .values(role="admin", password_hash=new_hash)
        )
        if not valid:
            connection.execute(
                update(refresh_tokens)
                .where(
                    refresh_tokens.c.user_id == row.user_id, refresh_tokens.c.revoked_at.is_(None)
                )
                .values(revoked_at=func.now())
            )
        return "updated"
