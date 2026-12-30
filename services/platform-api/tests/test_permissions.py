"""The permission matrix (task 6.6, ADR 0061): every route, called by everyone who might
call it, answers as `ROUTES` says. The table must name every route the app has, so a
new route cannot go out without saying who may call it. HTTP through httpx's
AsyncClient (`asgi`); the WebSocket, which httpx cannot open, through `client`."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from api_testing import ADMIN, ADMIN_PASSWORD, JWT_SECRET, closed, frame
from platform_api.auth import COOKIE
from platform_api.config import Settings
from platform_api.tokens import Tokens
from platform_api.users import User

ANYONE = "anyone"
REFRESH_COOKIE = "the refresh cookie"  # /api/auth/refresh: the cookie, never a bearer token
SIGNED_IN = "anyone signed in"
ADMINS = "admins only"
LOGIN = {"username": ADMIN, "password": ADMIN_PASSWORD}


@dataclass(frozen=True)
class Route:
    method: str
    path: str  # as the OpenAPI document names it
    access: str
    answers: int  # what it answers a caller it lets in, for the request below
    url: str = ""  # the path with its parameters, if it has any
    body: dict[str, Any] | None = None


ROUTES = [
    Route("GET", "/healthz", ANYONE, 200),
    Route("GET", "/readyz", ANYONE, 200),
    Route("POST", "/api/auth/login", ANYONE, 200, body=LOGIN),
    Route("POST", "/api/auth/demo", ANYONE, 200),
    Route("POST", "/api/auth/refresh", REFRESH_COOKIE, 200),
    Route("GET", "/api/auth/me", SIGNED_IN, 200),
    Route("GET", "/api/health", SIGNED_IN, 200),
    Route("GET", "/api/scores", SIGNED_IN, 200),
    Route("GET", "/api/logs", SIGNED_IN, 200),
    Route("GET", "/api/templates", SIGNED_IN, 200),
    Route("GET", "/api/anomalies", SIGNED_IN, 200),
    Route("GET", "/api/incidents", SIGNED_IN, 200),
    Route("GET", "/api/incidents/{incident_id}", SIGNED_IN, 404, url="/api/incidents/" + "0" * 32),
    Route("GET", "/api/models", SIGNED_IN, 200),
    Route("GET", "/api/model-events", SIGNED_IN, 200),
    Route("GET", "/api/retrainings", SIGNED_IN, 200),
    Route("POST", "/api/retrainings", ADMINS, 202),
    Route("GET", "/api/drift/scores", SIGNED_IN, 200),
    Route("GET", "/api/chaos/scenarios", SIGNED_IN, 200),
    Route("GET", "/api/chaos/faults", SIGNED_IN, 200),
    Route("POST", "/api/chaos/faults", SIGNED_IN, 201, body={"scenario": "db_outage"}),
    Route("GET", "/api/chaos/faults/{fault_id}", SIGNED_IN, 404, url="/api/chaos/faults/999"),
    # The fake chaos-controller stops any fault it is asked to.
    Route(
        "POST", "/api/chaos/faults/{fault_id}/stop", ADMINS, 200, url="/api/chaos/faults/999/stop"
    ),
    Route("GET", "/probe/admin", ADMINS, 200),  # conftest's, standing for later admin routes
    Route("POST", "/api/auth/logout", ANYONE, 204),  # last: it ends the caller's sign-in
]


@dataclass(frozen=True)
class Caller:
    role: str | None  # who the API should take it for: "viewer", "admin", or nobody
    token: str | None = None  # sent as `Authorization: Bearer`
    cookie: str | None = None  # the refresh cookie


def another_key() -> Caller:
    other = Tokens(secrets.token_urlsafe(48), timedelta(minutes=15), timedelta(days=7))
    return Caller(None, other.access(User(1, ADMIN, "admin")))


def expired() -> Caller:
    an_hour_ago = Tokens(
        JWT_SECRET,
        timedelta(minutes=15),
        timedelta(days=7),
        clock=lambda: datetime.now(UTC) - timedelta(hours=1),
    )
    return Caller(None, an_hour_ago.access(User(1, ADMIN, "admin")))


def signed_in(role: str, answer: httpx.Response) -> Caller:
    """The caller a sign-in's answer makes: its access token and its refresh cookie."""
    assert answer.status_code == 200, answer.text
    return Caller(role, answer.json()["access_token"], answer.cookies[COOKIE])


def caller(name: str, viewer: Caller, admin: Caller) -> Caller:
    """The caller called `name`; `viewer` and `admin` have signed in already."""
    match name:
        case "nobody":
            return Caller(None)
        case "a malformed token":
            return Caller(None, "not-a-token")
        case "a token signed with another key":
            return another_key()
        case "an expired token":
            return expired()
        case "a refresh token as the access token":
            return Caller(None, admin.cookie)
        case "the demo viewer":
            return viewer
        case "the admin":
            return admin
    raise AssertionError(name)


CALLERS = [
    "nobody",
    "a malformed token",
    "a token signed with another key",
    "an expired token",
    "a refresh token as the access token",
    "the demo viewer",
    "the admin",
]


def expected(route: Route, who: Caller) -> int:
    if route.access == ANYONE:
        return route.answers
    if route.access == REFRESH_COOKIE:
        return route.answers if who.cookie is not None else 401
    if who.role is None:
        return 401
    if route.access == ADMINS and who.role != "admin":
        return 403
    return route.answers


def test_the_table_names_every_route_of_the_app(app: FastAPI) -> None:
    document = app.openapi()
    routes = {(method.upper(), path) for path, item in document["paths"].items() for method in item}

    assert routes == {(route.method, route.path) for route in ROUTES}


def timed(method: str, path: str) -> float:
    """How many requests the histogram (ADR 0059) counted for the route, whatever it answered."""
    return sum(
        sample.value
        for metric in REGISTRY.collect()
        if metric.name == "http_server_request_duration_seconds"
        for sample in metric.samples
        if sample.name.endswith("_count")
        and sample.labels["method"] == method
        and sample.labels["route"] == path
    )


@pytest.mark.anyio
async def test_each_route_is_timed_under_the_path_the_document_names(
    asgi: httpx.AsyncClient,
) -> None:
    """Included without a prefix of its own, a router's routes would be timed under
    paths that leave out /api (ADR 0062)."""
    admin = signed_in("admin", await asgi.post("/api/auth/login", json=LOGIN))
    before = [timed(route.method, route.path) for route in ROUTES]
    for route in ROUTES:
        headers = {"Authorization": f"Bearer {admin.token}"}
        await asgi.request(route.method, route.url or route.path, json=route.body, headers=headers)
    after = [timed(route.method, route.path) for route in ROUTES]

    missed = [
        route.path for route, was, now in zip(ROUTES, before, after, strict=True) if now != was + 1
    ]
    assert missed == []


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """A dashboard that sends nothing is closed after half a second, not five."""
    return settings.model_copy(update={"live_sign_in_s": 0.5})


@pytest.mark.anyio
@pytest.mark.parametrize("name", CALLERS)
async def test_every_route_answers_each_caller_as_the_table_says(
    name: str, asgi: httpx.AsyncClient
) -> None:
    viewer = signed_in("viewer", await asgi.post("/api/auth/demo"))
    admin = signed_in("admin", await asgi.post("/api/auth/login", json=LOGIN))
    who = caller(name, viewer, admin)
    wrong = []
    for route in ROUTES:
        asgi.cookies.clear()  # only what the caller holds, never what sign-ins left
        headers = {}
        if who.token is not None:
            headers["Authorization"] = f"Bearer {who.token}"
        if who.cookie is not None:
            headers["Cookie"] = f"{COOKIE}={who.cookie}"
        answer = await asgi.request(
            route.method, route.url or route.path, json=route.body, headers=headers
        )
        if answer.status_code != expected(route, who):
            wrong.append(f"{route.method} {route.path}: {answer.status_code} {answer.text}")
        elif answer.status_code in (401, 403):
            assert answer.headers["content-type"] == "application/problem+json"
            if route.access != REFRESH_COOKIE and answer.status_code == 401:
                assert answer.headers["www-authenticate"] == "Bearer"

    assert wrong == []


@pytest.mark.parametrize("name", CALLERS)
def test_the_live_feed_lets_in_whoever_is_signed_in(name: str, client: TestClient) -> None:
    viewer = signed_in("viewer", client.post("/api/auth/demo"))
    admin = signed_in("admin", client.post("/api/auth/login", json=LOGIN))
    who = caller(name, viewer, admin)

    with client.websocket_connect("/api/ws/live") as socket:
        if who.token is not None:  # nobody sends nothing: LIVE_SIGN_IN_S runs out
            socket.send_json({"type": "auth", "token": who.token})
        if who.role is None:
            assert closed(socket, timeout_s=3)[0] == 4401
        else:
            assert frame(socket)["type"] == "ready"
