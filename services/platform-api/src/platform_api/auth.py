"""Signing in to the dashboard (ADR 0049): the /api/auth routes, and the checks other routes
use (`signed_in`, `admin_only`).

- **POST /api/auth/login** (username and password) and **POST /api/auth/demo** (the "Try the
  demo" button) start a sign-in. **POST /api/auth/refresh** gives a new access token for the
  refresh cookie, and replaces the cookie. **POST /api/auth/logout** ends the sign-in.
  **GET /api/auth/me** says who the access token is for.
- The answer to the first three is the access token, in the body. The dashboard keeps it
  in memory, never in localStorage. The refresh token goes in an httpOnly cookie that
  page scripts cannot read: Secure, SameSite=Strict, and sent to /api/auth only.
- Every failure to sign in is the same 401 "wrong username or password", for an unknown
  user too (users.authenticate takes as long).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from fastapi.responses import Response as PlainResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import Engine

from platform_api import passwords, sessions
from platform_api.config import PREFIX, Settings
from platform_api.controller import Controller
from platform_api.registry import Registry
from platform_api.tokens import InvalidTokenError, Tokens
from platform_api.users import DEMO, Role, User, authenticate, demo_account
from py_common.logs import get_logger

logger = get_logger()

COOKIE = "refresh_token"
COOKIE_PATH = f"{PREFIX}/auth"  # the refresh cookie goes to the sign-in routes only

router = APIRouter(prefix=COOKIE_PATH, tags=["auth"])
_bearer = HTTPBearer(auto_error=False, description="The access token from /api/auth/login")


@dataclass(frozen=True)
class Services:
    """What the routes need, kept on the app (`app.state.services`)."""

    settings: Settings
    engine: Engine
    tokens: Tokens
    registry: Registry
    controller: Controller

    def now(self) -> datetime:
        return self.tokens.now()


def services(request: Request) -> Services:
    found: Services = request.app.state.services
    return found


Needs = Annotated[Services, Depends(services)]


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=passwords.MAX_LENGTH)


class Me(BaseModel):
    username: str
    role: Role


class SignedIn(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 (the scheme's name, OAuth 2)
    expires_in: int = Field(description="Seconds the access token stays good")
    user: Me


# ------------------------------------------------------------------ checks for routes


def signed_in(
    needs: Needs,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    """The user of a good access token, or 401."""
    if credentials is None:
        raise _unauthorized("not signed in")
    try:
        return needs.tokens.read_access(credentials.credentials)
    except InvalidTokenError:
        raise _unauthorized("access token not valid or expired") from None


def admin_only(user: Annotated[User, Depends(signed_in)]) -> User:
    """A signed-in admin, or 403."""
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admins only")
    return user


# ------------------------------------------------------------------ routes


@router.post("/login", responses={401: {"description": "Wrong username or password"}})
def login(credentials: Credentials, needs: Needs, response: Response) -> SignedIn:
    user = authenticate(needs.engine, credentials.username, credentials.password)
    if user is None:
        logger.info("sign-in refused")  # never the username: it may be a mistyped password
        raise _unauthorized("wrong username or password")
    logger.info("signed in", user=user.username, role=user.role)
    return _start(needs, user, response)


@router.post(
    "/demo",
    responses={
        404: {"description": "The demo is turned off here"},
        503: {"description": "The demo account is missing: run migrate"},
    },
)
def demo(needs: Needs, response: Response) -> SignedIn:
    """The "Try the demo" button: signs in as the demo viewer, with no password."""
    if not needs.settings.demo_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no demo here")
    user = _demo_user(needs)
    logger.info("signed in", user=user.username, role=user.role)
    return _start(needs, user, response)


@router.post(
    "/refresh",
    responses={401: {"description": "Not signed in, signed out, or refreshed by another tab"}},
)
def refresh(
    needs: Needs,
    response: Response,
    refresh_token: Annotated[str | None, Cookie(alias=COOKIE)] = None,
) -> SignedIn:
    if refresh_token is None:
        raise _unauthorized("not signed in")
    try:
        claims = needs.tokens.read_refresh(refresh_token)
    except InvalidTokenError:
        raise _signed_out(needs) from None
    outcome = sessions.rotate(needs.engine, claims.token_id, needs.now(), needs.tokens.refresh_for)
    if not isinstance(outcome, sessions.Rotated):
        if outcome == "reused":
            logger.warning("refresh token used twice: sign-in revoked", user_id=claims.user_id)
        if outcome == "raced":  # another tab refreshed first; the cookie has its new token
            raise _unauthorized("refreshed by another tab: try again")
        raise _signed_out(needs)
    if outcome.user.username == DEMO and not needs.settings.demo_enabled:
        raise _signed_out(needs)
    _set_cookie(needs, response, outcome.issued)
    return _answer(needs, outcome.user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    needs: Needs,
    response: Response,
    refresh_token: Annotated[str | None, Cookie(alias=COOKIE)] = None,
) -> None:
    """Ends this sign-in. Its access token stays good until it expires."""
    if refresh_token is not None:
        try:
            claims = needs.tokens.read_refresh(refresh_token)
        except InvalidTokenError:
            pass
        else:
            sessions.end(needs.engine, claims.token_id, needs.now())
    _forget(needs, response)


@router.get("/me")
def me(user: Annotated[User, Depends(signed_in)]) -> Me:
    return Me(username=user.username, role=user.role)


# ------------------------------------------------------------------ helpers


def _start(needs: Needs, user: User, response: Response) -> SignedIn:
    issued = sessions.start(needs.engine, user, needs.now(), needs.tokens.refresh_for)
    _set_cookie(needs, response, issued)
    return _answer(needs, user)


def _answer(needs: Needs, user: User) -> SignedIn:
    return SignedIn(
        access_token=needs.tokens.access(user),
        expires_in=int(needs.tokens.access_for.total_seconds()),
        user=Me(username=user.username, role=user.role),
    )


def _demo_user(needs: Needs) -> User:
    found = demo_account(needs.engine)
    if found is None:  # migration 0002 makes it: the database is not migrated
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no demo account")
    return found


def _set_cookie(needs: Needs, response: Response, issued: sessions.Issued) -> None:
    response.set_cookie(
        COOKIE,
        needs.tokens.refresh(issued.token_id, issued.user_id),
        max_age=int(needs.tokens.refresh_for.total_seconds()),
        path=COOKIE_PATH,
        secure=needs.settings.cookie_secure,
        httponly=True,
        samesite="strict",
    )


def _forget(needs: Needs, response: Response) -> None:
    """Tells the browser to drop the refresh cookie."""
    response.delete_cookie(
        COOKIE,
        path=COOKIE_PATH,
        secure=needs.settings.cookie_secure,
        httponly=True,
        samesite="strict",
    )


def _signed_out(needs: Needs) -> HTTPException:
    """401, dropping a refresh cookie that no longer works. An error is a new response,
    so the cookie goes in the error's own headers."""
    cleared = PlainResponse()
    _forget(needs, cleared)
    return _unauthorized("signed out", {"Set-Cookie": cleared.headers["set-cookie"]})


def _unauthorized(detail: str, headers: dict[str, str] | None = None) -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        detail,
        headers={"WWW-Authenticate": "Bearer", **(headers or {})},
    )
