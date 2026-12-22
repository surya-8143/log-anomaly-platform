"""Access and refresh tokens: signed with HS256 and JWT_SECRET, each accepted only as its
own kind, only within its time, never with another algorithm."""

import warnings
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import jwt
import pytest
from jwt.warnings import InsecureKeyLengthWarning

from api_testing import JWT_SECRET
from platform_api.tokens import ACCESS, ISSUER, REFRESH, InvalidTokenError, Tokens
from platform_api.users import User

ADA = User(7, "ada", "admin")


def tokens(clock: datetime | None = None) -> Tokens:
    return Tokens(
        JWT_SECRET,
        access_for=timedelta(minutes=15),
        refresh_for=timedelta(days=7),
        clock=(lambda: clock) if clock else lambda: datetime.now(UTC),
    )


def signed(claims: dict[str, Any], secret: str = JWT_SECRET, algorithm: str = "HS256") -> str:
    now = datetime.now(UTC)
    every = {
        "iss": ISSUER,
        "aud": ACCESS,
        "sub": "7",
        "iat": now,
        "exp": now + timedelta(minutes=1),
    }
    with warnings.catch_warnings():  # HS512 wants a longer key; it is refused anyway
        warnings.simplefilter("ignore", InsecureKeyLengthWarning)
        return jwt.encode({**every, **claims}, secret, algorithm=algorithm)


def test_an_access_token_says_who_and_with_what_role() -> None:
    token = tokens().access(ADA)

    assert tokens().read_access(token) == ADA
    claims = jwt.decode(token, options={"verify_signature": False})
    assert (claims["sub"], claims["name"], claims["role"], claims["aud"]) == (
        "7",
        "ada",
        "admin",
        ACCESS,
    )
    assert claims["exp"] - claims["iat"] == 15 * 60


def test_a_refresh_token_carries_only_its_id_and_user() -> None:
    token_id = uuid4()
    token = tokens().refresh(token_id, 7)

    claims = tokens().read_refresh(token)

    assert (claims.token_id, claims.user_id) == (token_id, 7)
    assert set(jwt.decode(token, options={"verify_signature": False})) == {
        "iss",
        "aud",
        "sub",
        "iat",
        "exp",
        "jti",
    }


def test_neither_kind_is_accepted_as_the_other() -> None:
    with pytest.raises(InvalidTokenError):
        tokens().read_access(tokens().refresh(uuid4(), 7))
    with pytest.raises(InvalidTokenError):
        tokens().read_refresh(tokens().access(ADA))


def test_the_audience_alone_tells_the_kinds_apart() -> None:
    """Each kind's own claims also differ, but a token with both kinds' claims is still
    only the kind its audience says (`aud`): the claims may change, the audience not."""
    both = {"name": "ada", "role": "admin", "jti": str(uuid4())}

    with pytest.raises(InvalidTokenError):
        tokens().read_access(signed({**both, "aud": REFRESH}))
    with pytest.raises(InvalidTokenError):
        tokens().read_refresh(signed({**both, "aud": ACCESS}))
    assert tokens().read_access(signed({**both, "aud": ACCESS})) == ADA
    assert tokens().read_refresh(signed({**both, "aud": REFRESH})).user_id == 7


def test_an_expired_token_is_refused() -> None:
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)

    with pytest.raises(InvalidTokenError, match="ExpiredSignatureError"):
        tokens().read_access(tokens(an_hour_ago).access(ADA))


@pytest.mark.parametrize(
    "token",
    [
        signed({}, secret="another-secret-that-is-also-long-enough"),  # not ours
        signed({"role": "owner", "name": "ada"}),  # no such role
        signed({"name": "ada"}),  # no role
        signed({"role": "admin", "name": "ada", "iss": "someone-else"}),
        signed({"role": "admin", "name": "ada", "sub": "not-a-number"}),
        signed({"role": "admin", "name": "ada"}, algorithm="HS512"),  # its own algorithm
        jwt.encode({"sub": "7", "role": "admin", "name": "ada"}, key="", algorithm="none"),
        "not a token",
    ],
)
def test_a_token_not_made_here_as_an_access_token_is_refused(token: str) -> None:
    with pytest.raises(InvalidTokenError):
        tokens().read_access(token)


def test_a_changed_role_breaks_the_signature() -> None:
    header, payload, signature = tokens().access(User(7, "ada", "viewer")).split(".")
    claims = jwt.decode(f"{header}.{payload}.{signature}", options={"verify_signature": False})
    guess = "a guess at the secret, long enough to sign"
    forged = jwt.encode({**claims, "role": "admin"}, guess, algorithm="HS256").split(".")[1]

    with pytest.raises(InvalidTokenError, match="InvalidSignatureError"):
        tokens().read_access(f"{header}.{forged}.{signature}")


def test_a_refresh_token_needs_a_token_id() -> None:
    token = signed({"aud": REFRESH, "jti": "not-a-uuid"})

    with pytest.raises(InvalidTokenError, match="token ID"):
        tokens().read_refresh(token)
