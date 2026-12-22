"""Requests at once (task 6.6, ADR 0061): what one request at a time cannot show. httpx's
AsyncClient sends them together; the API's routes, plain functions, run in threads of
their own, so their transactions overlap, as with several browser tabs."""

from __future__ import annotations

import threading
import time
from collections.abc import Awaitable, Callable, Sequence

import anyio
import httpx
import pytest
from sqlalchemy import Connection, Engine, text

from api_testing import ADMIN, ADMIN_PASSWORD, FakeController
from platform_api import passwords
from platform_api.auth import COOKIE
from platform_api.config import Settings

AT_ONCE = 5
LIMIT = 10  # requests a minute per user here, above what the other tests send
LOGIN = {"username": ADMIN, "password": ADMIN_PASSWORD}

pytestmark = pytest.mark.anyio


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"requests_per_minute": LIMIT})


async def together(
    calls: Sequence[Callable[[], Awaitable[httpx.Response]]], held: Connection | None = None
) -> list[httpx.Response]:
    """The answers to `calls`, all sent before any is answered, in their order.

    With `held`, a transaction of the test's holding a lock every call needs: they all
    wait for it, then it ends and they go at once. Without it, a call may finish before
    the next one reaches the database, and a missing lock would never show."""
    answers: list[httpx.Response | None] = [None] * len(calls)

    async def run(index: int) -> None:
        answers[index] = await calls[index]()

    async with anyio.create_task_group() as group:
        for index in range(len(calls)):
            group.start_soon(run, index)
        if held is not None:
            try:
                await waiting_for_locks(held.engine, len(calls))
            finally:
                held.rollback()  # else the calls wait for ever, and so does the test
    return [answer for answer in answers if answer is not None]


async def waiting_for_locks(engine: Engine, count: int) -> None:
    """Until `count` of the database's sessions wait for a lock."""
    deadline = time.monotonic() + 10
    with engine.connect() as watcher:
        while True:
            waiting = watcher.execute(WAITING).scalar_one()
            watcher.rollback()  # pg_stat_activity is read once per transaction
            if waiting >= count:
                return
            assert time.monotonic() < deadline, f"{waiting} of {count} calls waited for the lock"
            await anyio.sleep(0.02)


WAITING = text(
    "SELECT count(*) FROM pg_stat_activity"
    " WHERE wait_event_type = 'Lock' AND datname = current_database()"
)


async def test_refreshes_at_once_with_one_cookie_let_one_through(
    asgi: httpx.AsyncClient, engine: Engine
) -> None:
    """Tabs sharing a cookie refresh together: one gets the new token, the others are told
    to try again, and nothing is revoked (ADR 0049)."""
    cookie = (await asgi.post("/api/auth/demo")).cookies[COOKIE]
    asgi.cookies.clear()
    headers = {"Cookie": f"{COOKIE}={cookie}"}

    with engine.connect() as held:
        held.execute(text("SELECT 1 FROM api.refresh_tokens FOR UPDATE"))  # every token's row
        answers = await together(
            [lambda: asgi.post("/api/auth/refresh", headers=headers)] * AT_ONCE, held
        )

    assert sorted(answer.status_code for answer in answers) == [200] + [401] * (AT_ONCE - 1)
    for answer in answers:
        if answer.status_code == 401:
            assert answer.json()["detail"] == "refreshed by another tab: try again"
    [won] = [answer for answer in answers if answer.status_code == 200]
    asgi.cookies.clear()
    again = await asgi.post(
        "/api/auth/refresh", headers={"Cookie": f"{COOKIE}={won.cookies[COOKIE]}"}
    )
    assert again.status_code == 200, again.text


async def test_demo_starts_at_once_start_one_fault(
    asgi: httpx.AsyncClient, engine: Engine, controller: FakeController
) -> None:
    """Viewers press "start" together: one fault starts, the others wait their 10 minutes
    (ADR 0054)."""
    tokens = [(await asgi.post("/api/auth/demo")).json()["access_token"] for _ in range(AT_ONCE)]
    calls = [
        lambda token=token: asgi.post(
            "/api/chaos/faults",
            json={"scenario": "db_outage"},
            headers={"Authorization": f"Bearer {token}"},
        )
        for token in tokens
    ]

    with engine.connect() as held:
        # Every start reads the starts so far: none reads them until all are waiting.
        held.execute(text("LOCK TABLE api.chaos_starts IN ACCESS EXCLUSIVE MODE"))
        answers = await together(calls, held)

    assert sorted(answer.status_code for answer in answers) == [201] + [429] * (AT_ONCE - 1)
    for answer in answers:
        if answer.status_code == 429:
            # Each request reads the clock as it starts; the one that started its fault may
            # have read it a moment after another, which then waits 600 s and that moment.
            assert 600 <= int(answer.headers["retry-after"]) <= 601
    assert controller.next_id == 2  # the controller was asked to start one


async def test_requests_at_once_count_exactly_up_to_the_limit(asgi: httpx.AsyncClient) -> None:
    token = (await asgi.post("/api/auth/demo")).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    answers = await together(
        [lambda: asgi.get("/api/chaos/scenarios", headers=headers)] * (LIMIT + 3)
    )

    assert sorted(answer.status_code for answer in answers) == [200] * LIMIT + [429] * 3


async def test_sign_ins_at_once_hash_two_at_a_time(
    asgi: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each argon2 check takes 64 MiB: sign-ins at once take turns (passwords.AT_ONCE)."""
    running, most = 0, 0
    lock = threading.Lock()
    verify = passwords._hasher.verify_and_update

    def counted(password: str, password_hash: str) -> tuple[bool, str | None]:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        try:
            return verify(password, password_hash)
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(passwords._hasher, "verify_and_update", counted)

    answers = await together([lambda: asgi.post("/api/auth/login", json=LOGIN)] * 6)

    assert [answer.status_code for answer in answers] == [200] * 6
    assert most == passwords.AT_ONCE == 2
