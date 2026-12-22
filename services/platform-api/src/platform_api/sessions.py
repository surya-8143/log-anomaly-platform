"""Sign-ins and their refresh tokens, in api.refresh_tokens (ADR 0049).

A sign-in starts a **family**. Each refresh replaces the family's current token with a
new one, so a refresh token works once:

- **Reuse:** a token that was already replaced coming back means two copies exist, one
  of them perhaps stolen. Both are refused and the whole family is revoked, so whoever
  holds the newer token must sign in again too.
- **Two tabs at once:** a token replaced less than `RACE_S` seconds ago is refused
  without revoking anything. Both tabs share one cookie, so the slower tab gets the
  new one and can try again.
- **Logout** revokes the family. A new password for the admin (users.seed_admin)
  revokes all of that user's families.

Access tokens are not in the table: one already issued stays good until it expires
(15 min by default), after a logout too.

Rows expired for a day are deleted at each new sign-in.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, delete, insert, select, update

from platform_api.store import refresh_tokens, users
from platform_api.users import User

RACE_S = 10
KEEP_EXPIRED = timedelta(days=1)

Refused = Literal["unknown", "expired", "revoked", "reused", "raced"]


@dataclass(frozen=True)
class Issued:
    token_id: UUID
    family_id: UUID
    user_id: int
    expires_at: datetime


@dataclass(frozen=True)
class Rotated:
    user: User
    issued: Issued


def start(engine: Engine, user: User, now: datetime, lasts: timedelta) -> Issued:
    """A new sign-in for `user`: its first refresh token."""
    with engine.begin() as connection:
        connection.execute(
            delete(refresh_tokens).where(refresh_tokens.c.expires_at < now - KEEP_EXPIRED)
        )
        return _issue(connection, uuid4(), user.user_id, now, lasts)


def rotate(engine: Engine, token_id: UUID, now: datetime, lasts: timedelta) -> Rotated | Refused:
    """The user of this refresh token and its replacement, or why it is refused."""
    with engine.begin() as connection:
        row = connection.execute(
            select(
                refresh_tokens.c.family_id,
                refresh_tokens.c.expires_at,
                refresh_tokens.c.replaced_at,
                refresh_tokens.c.revoked_at,
                users.c.user_id,
                users.c.username,
                users.c.role,
            )
            .join(users, users.c.user_id == refresh_tokens.c.user_id)
            .where(refresh_tokens.c.token_id == token_id)
            .with_for_update(of=refresh_tokens)
        ).one_or_none()
        if row is None:
            return "unknown"
        if row.revoked_at is not None:
            return "revoked"
        if row.expires_at <= now:
            return "expired"
        if row.replaced_at is not None:
            if now - row.replaced_at < timedelta(seconds=RACE_S):
                return "raced"
            _revoke(connection, row.family_id, now)
            return "reused"
        connection.execute(
            update(refresh_tokens)
            .where(refresh_tokens.c.token_id == token_id)
            .values(replaced_at=now)
        )
        issued = _issue(connection, row.family_id, row.user_id, now, lasts)
        return Rotated(User(row.user_id, row.username, row.role), issued)


def end(engine: Engine, token_id: UUID, now: datetime) -> None:
    """Logout: revokes the sign-in this token belongs to, if any."""
    with engine.begin() as connection:
        family = connection.execute(
            select(refresh_tokens.c.family_id).where(refresh_tokens.c.token_id == token_id)
        ).scalar_one_or_none()
        if family is not None:
            _revoke(connection, family, now)


def _issue(
    connection: Connection, family_id: UUID, user_id: int, now: datetime, lasts: timedelta
) -> Issued:
    issued = Issued(uuid4(), family_id, user_id, now + lasts)
    connection.execute(
        insert(refresh_tokens).values(
            token_id=issued.token_id,
            family_id=family_id,
            user_id=user_id,
            issued_at=now,
            expires_at=issued.expires_at,
        )
    )
    return issued


def _revoke(connection: Connection, family_id: UUID, now: datetime) -> None:
    connection.execute(
        update(refresh_tokens)
        .where(refresh_tokens.c.family_id == family_id, refresh_tokens.c.revoked_at.is_(None))
        .values(revoked_at=now)
    )
