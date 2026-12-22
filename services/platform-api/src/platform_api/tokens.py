"""The API's tokens (ADR 0049): JSON Web Tokens signed with HS256 and JWT_SECRET.

- **Access token** (15 min by default): who the user is and their role. The dashboard
  keeps it in memory and sends it as `Authorization: Bearer`. Checking one needs no
  database: the signature and the expiry say it is good.
- **Refresh token** (7 days by default): only its ID (`jti`) and its user. It lives in an
  httpOnly cookie and is good only while its row in api.refresh_tokens says so
  (sessions.py).

Each kind has its own audience (`aud`), so neither is accepted as the other. Only HS256
is accepted when reading, so a token cannot choose its own algorithm (or "none").
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, get_args
from uuid import UUID

import jwt

from platform_api.users import Role, User

ISSUER = "platform-api"
ACCESS = "platform-api:access"
REFRESH = "platform-api:refresh"
ALGORITHM = "HS256"


class InvalidTokenError(Exception):
    """Not a token this API signed, of this kind, still within its time."""


@dataclass(frozen=True)
class RefreshClaims:
    token_id: UUID
    user_id: int


def wall_clock() -> datetime:
    return datetime.now(UTC)


class Tokens:
    def __init__(
        self,
        secret: str,
        access_for: timedelta,
        refresh_for: timedelta,
        clock: Callable[[], datetime] = wall_clock,
    ) -> None:
        self._secret = secret
        self.access_for = access_for
        self.refresh_for = refresh_for
        self._clock = clock

    def now(self) -> datetime:
        return self._clock()

    def access(self, user: User) -> str:
        return self._sign(
            ACCESS,
            str(user.user_id),
            self.access_for,
            {"name": user.username, "role": user.role},
        )

    def read_access(self, token: str) -> User:
        user, _ = self.read_access_until(token)
        return user

    def read_access_until(self, token: str) -> tuple[User, datetime]:
        """The user of a good access token, and when it expires (the live feed closes
        then, ADR 0056)."""
        claims = self._read(token, ACCESS, ("name", "role"))
        role, name = claims["role"], claims["name"]
        if role not in get_args(Role) or not isinstance(name, str):
            raise InvalidTokenError("unknown role")
        return User(_user_id(claims), name, role), datetime.fromtimestamp(claims["exp"], UTC)

    def refresh(self, token_id: UUID, user_id: int) -> str:
        return self._sign(REFRESH, str(user_id), self.refresh_for, {"jti": str(token_id)})

    def read_refresh(self, token: str) -> RefreshClaims:
        claims = self._read(token, REFRESH, ("jti",))
        try:
            token_id = UUID(claims["jti"])
        except (TypeError, ValueError) as exc:
            raise InvalidTokenError("not a token ID") from exc
        return RefreshClaims(token_id, _user_id(claims))

    def _sign(self, audience: str, subject: str, lasts: timedelta, extra: dict[str, Any]) -> str:
        now = self._clock()
        claims = {
            "iss": ISSUER,
            "aud": audience,
            "sub": subject,
            "iat": now,
            "exp": now + lasts,
            **extra,
        }
        return jwt.encode(claims, self._secret, algorithm=ALGORITHM)

    def _read(self, token: str, audience: str, extra: tuple[str, ...]) -> dict[str, Any]:
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                self._secret,
                algorithms=[ALGORITHM],
                audience=audience,
                issuer=ISSUER,
                options={"require": ["iss", "aud", "sub", "iat", "exp", *extra]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidTokenError(type(exc).__name__) from exc
        return claims


def _user_id(claims: dict[str, Any]) -> int:
    try:
        return int(claims["sub"])
    except (TypeError, ValueError) as exc:
        raise InvalidTokenError("not a user ID") from exc
