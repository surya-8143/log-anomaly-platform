"""Signing in over HTTP (/api/auth): the access token in the body, the refresh token in an
httpOnly cookie, the same 401 for every failed sign-in, the demo button, refresh with
rotation and reuse detection, logout, and the checks other routes use."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import Engine

from api_testing import ADMIN, ADMIN_PASSWORD, JWT_SECRET, FakeFeed, Logged, problem
from ingestor_testing import Database
from platform_api.app import create_app
from platform_api.auth import COOKIE
from platform_api.config import Settings
from platform_api.tokens import Tokens
from platform_api.users import User, seed_admin

WRONG = problem(401, "wrong username or password")


def login(client: TestClient, username: str = ADMIN, password: str = ADMIN_PASSWORD) -> Response:
    answer: Response = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    return answer


def bearer(answer: Response) -> dict[str, str]:
    return {"Authorization": f"Bearer {answer.json()['access_token']}"}


def with_cookie(token: str) -> dict[str, str]:
    """A request carrying this refresh cookie, whatever the client's own jar holds."""
    return {"Cookie": f"{COOKIE}={token}"}


def cookie_header(answer: Response) -> str:
    [header] = answer.headers.get_list("set-cookie")
    return header


def dropped(answer: Response) -> bool:
    """Whether the answer tells the browser to drop the refresh cookie: a browser drops
    only the cookie of the same name and path."""
    name, *attributes = (part.strip().lower() for part in cookie_header(answer).split(";"))
    return name.startswith(f"{COOKIE}=") and {"max-age=0", "path=/api/auth"} <= set(attributes)


def test_signing_in_gives_an_access_token_and_a_refresh_cookie(client: TestClient) -> None:
    answer = login(client)

    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"access_token", "token_type", "expires_in", "user"}
    assert (body["token_type"], body["expires_in"], body["user"]) == (
        "bearer",
        15 * 60,
        {"username": "admin", "role": "admin"},
    )
    attributes = [part.strip().lower() for part in cookie_header(answer).split(";")]
    assert attributes[0].startswith(f"{COOKIE}=")
    assert set(attributes[1:]) == {
        "httponly",
        "secure",
        "samesite=strict",
        "path=/api/auth",
        f"max-age={7 * 24 * 3600}",
    }
    assert body["access_token"] not in cookie_header(answer)
    assert client.get("/api/auth/me", headers=bearer(answer)).json() == {
        "username": "admin",
        "role": "admin",
    }


@pytest.mark.parametrize(
    ("username", "password"),
    [
        (ADMIN, "not the admin password"),
        ("nobody", ADMIN_PASSWORD),
        ("demo", "anything at all"),
    ],
)
def test_every_failed_sign_in_gets_the_same_answer_and_no_cookie(
    client: TestClient, username: str, password: str
) -> None:
    answer = login(client, username, password)

    assert (answer.status_code, answer.json()) == (401, WRONG)
    assert answer.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in answer.headers


def test_a_failed_sign_in_logs_neither_the_username_nor_the_password(
    client: TestClient, logged: Logged
) -> None:
    client_logs = logging.getLogger("httpx")  # the test client's own request lines
    level = client_logs.level
    client_logs.setLevel(logging.WARNING)
    try:
        login(client, "admni", "hunter2-typed-in-the-wrong-box")
    finally:
        client_logs.setLevel(level)

    assert [line["msg"] for line in logged.lines()] == ["sign-in refused"]
    assert "admni" not in logged.text
    assert "hunter2" not in logged.text


@pytest.mark.parametrize(
    "body",
    [
        {"username": "admin"},
        {"username": "", "password": "x"},
        {"username": "admin", "password": "x" * 1025},
        {"username": "a" * 65, "password": "x"},
    ],
)
def test_a_malformed_sign_in_is_refused_before_any_check(
    client: TestClient, body: dict[str, str]
) -> None:
    assert client.post("/api/auth/login", json=body).status_code == 422


def test_the_demo_button_signs_in_as_the_demo_viewer(client: TestClient) -> None:
    answer = client.post("/api/auth/demo")

    assert answer.status_code == 200
    assert answer.json()["user"] == {"username": "demo", "role": "viewer"}
    assert client.get("/api/auth/me", headers=bearer(answer)).json() == {
        "username": "demo",
        "role": "viewer",
    }
    assert COOKIE in client.cookies


def test_without_the_demo_there_is_no_button_and_no_demo_refresh(
    client: TestClient, settings: Settings, engine: Engine
) -> None:
    demo_cookie = client.post("/api/auth/demo").cookies[COOKIE]
    no_demo = create_app(
        settings.model_copy(update={"demo_enabled": False}), engine, feed=FakeFeed()
    )

    with TestClient(no_demo, base_url="https://testserver") as without:
        assert without.post("/api/auth/demo").status_code == 404
        assert (
            without.post("/api/auth/refresh", headers=with_cookie(demo_cookie)).status_code == 401
        )


def test_refreshing_gives_a_new_access_token_and_replaces_the_cookie(
    client: TestClient,
) -> None:
    first = login(client).cookies[COOKIE]

    answer = client.post("/api/auth/refresh")

    assert answer.status_code == 200
    assert answer.json()["user"] == {"username": "admin", "role": "admin"}
    assert client.get("/api/auth/me", headers=bearer(answer)).status_code == 200
    assert client.cookies[COOKIE] != first


def test_a_second_tab_refreshing_with_the_old_cookie_is_told_to_try_again(
    client: TestClient,
) -> None:
    old = login(client).cookies[COOKIE]
    assert client.post("/api/auth/refresh").status_code == 200

    raced = client.post("/api/auth/refresh", headers=with_cookie(old))

    assert (raced.status_code, raced.json()["detail"]) == (
        401,
        "refreshed by another tab: try again",
    )
    assert client.post("/api/auth/refresh").status_code == 200  # the new cookie still works


def test_a_refresh_cookie_used_again_later_signs_everyone_with_it_out(
    client: TestClient, api: Database
) -> None:
    stolen = login(client).cookies[COOKIE]
    owners = client.post("/api/auth/refresh").cookies[COOKIE]
    # A minute later, past the two-tabs allowance (sessions.RACE_S).
    api.execute("UPDATE api.refresh_tokens SET replaced_at = replaced_at - interval '1 minute'")

    thief = client.post("/api/auth/refresh", headers=with_cookie(stolen))

    assert (thief.status_code, thief.json()["detail"]) == (401, "signed out")
    assert dropped(thief)
    assert client.post("/api/auth/refresh", headers=with_cookie(owners)).status_code == 401


@pytest.mark.parametrize("cookie", [None, "not a token"])
def test_refreshing_without_a_good_cookie_is_refused(
    client: TestClient, cookie: str | None
) -> None:
    client.cookies.clear()
    answer = client.post("/api/auth/refresh", headers=with_cookie(cookie) if cookie else None)

    assert answer.status_code == 401
    if cookie:
        assert dropped(answer)


def test_logging_out_ends_the_sign_in_and_drops_the_cookie(client: TestClient) -> None:
    signed_in = login(client)

    answer = client.post("/api/auth/logout")

    assert answer.status_code == 204
    assert dropped(answer)
    refresh = client.post("/api/auth/refresh", headers=with_cookie(signed_in.cookies[COOKIE]))
    assert refresh.status_code == 401
    # The access token stays good until it expires (ADR 0049).
    assert client.get("/api/auth/me", headers=bearer(signed_in)).status_code == 200
    assert client.post("/api/auth/logout").status_code == 204  # again: nothing to end


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer not-a-token", "Basic YWRtaW46YWRtaW4="],
)
def test_who_am_i_needs_a_good_access_token(client: TestClient, authorization: str | None) -> None:
    headers = {"Authorization": authorization} if authorization else {}

    answer = client.get("/api/auth/me", headers=headers)

    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == "Bearer"


def test_a_refresh_token_is_no_access_token(client: TestClient) -> None:
    refresh_token = login(client).cookies[COOKIE]

    assert (
        client.get("/api/auth/me", headers={"Authorization": f"Bearer {refresh_token}"}).status_code
        == 401
    )


def test_an_expired_access_token_is_refused(client: TestClient, engine: Engine) -> None:
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
    old = Tokens(JWT_SECRET, timedelta(minutes=15), timedelta(days=7), lambda: an_hour_ago)
    token = old.access(User(1, "admin", "admin"))

    answer = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert (answer.status_code, answer.json()["detail"]) == (
        401,
        "access token not valid or expired",
    )


def test_only_an_admin_passes_admin_only(client: TestClient) -> None:
    admin = login(client)
    demo = client.post("/api/auth/demo")

    assert client.get("/probe/admin", headers=bearer(admin)).json() == {"user": "admin"}
    assert client.get("/probe/admin", headers=bearer(demo)).status_code == 403
    assert client.get("/probe/admin").status_code == 401


def test_a_new_admin_password_signs_the_admin_out(client: TestClient, engine: Engine) -> None:
    login(client)

    seed_admin(engine, ADMIN, "the admin's new password")

    assert client.post("/api/auth/refresh").status_code == 401
    assert login(client).status_code == 401
    assert login(client, password="the admin's new password").status_code == 200


def test_the_health_check_needs_no_sign_in(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
