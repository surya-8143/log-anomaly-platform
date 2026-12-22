"""Rate limits (ADR 0058): the count itself (`Limiter`), and the app's routes counted per
address or per user, answered 429 with Retry-After past their limit."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import settings as tries
from hypothesis import strategies as st

from api_testing import ADMIN, ADMIN_PASSWORD, Logged, Ticks, problem
from platform_api.config import Settings
from platform_api.limits import Limiter

WINDOW = 60.0
START = 1_000 * WINDOW  # a window's start


def limiter(limit: int, max_keys: int = 100) -> tuple[Limiter, Ticks]:
    ticks = Ticks()
    ticks.now = START
    return Limiter(limit, WINDOW, clock=ticks, max_keys=max_keys), ticks


# ---------------------------------------------------------------- the count


def test_a_key_gets_its_limit_then_waits_for_the_window_to_slide() -> None:
    count, ticks = limiter(3)

    assert [count.take("a") for _ in range(3)] == [None, None, None]
    wait = count.take("a")

    # The next window starts with these 3 as "before"; they fade until 3 * (1 - x) + 1
    # <= 3, at x = 1/3 of it: 60 + 20 s.
    assert wait == pytest.approx(80.0)
    ticks.advance(79.9)
    assert count.take("a") is not None
    ticks.advance(0.1 + 1e-9)
    assert count.take("a") is None


def test_within_a_window_it_waits_for_the_last_one_to_fade() -> None:
    count, ticks = limiter(3)
    for _ in range(3):
        count.take("a")
    ticks.advance(WINDOW + 30)  # half of the last window still counts: 1.5
    assert count.take("a") is None  # 1.5 + 1 counted

    wait = count.take("a")  # 1.5 + 1 + 1 > 3: until the last one counts 1, at 40 s

    assert wait == pytest.approx(10.0)


def test_keys_are_counted_apart() -> None:
    count, _ = limiter(1)

    assert (count.take("a"), count.take("b")) == (None, None)
    assert count.take("a") is not None


def test_a_refused_request_is_not_counted() -> None:
    count, ticks = limiter(2)
    count.take("a")
    count.take("a")
    first = count.take("a")
    assert first is not None
    for _ in range(50):  # asking again and again
        again = count.take("a")
        assert again == first
    ticks.advance(first + 1e-9)
    assert count.take("a") is None


def test_past_max_keys_the_least_recently_used_is_forgotten() -> None:
    count, _ = limiter(1, max_keys=2)
    count.take("a")
    count.take("b")
    count.take("a")  # refused, but used: b is now the oldest
    count.take("c")  # b forgotten

    assert count.take("a") is not None  # still counted
    assert count.take("b") is None  # anew


def _history(limit: int, gaps: list[float]) -> tuple[Limiter, Ticks, float | None]:
    count, ticks = limiter(limit)
    wait = None
    for gap in gaps:
        ticks.advance(gap)
        wait = count.take("a")
    return count, ticks, wait


@tries(max_examples=300, deadline=None)
@given(
    limit=st.integers(1, 6),
    gaps=st.lists(st.floats(0, 100, allow_nan=False), min_size=1, max_size=25),
)
def test_retry_after_is_exactly_when_the_next_request_counts(limit: int, gaps: list[float]) -> None:
    *_, wait = _history(limit, gaps)
    if wait is None:
        return
    count, ticks, _ = _history(limit, gaps)  # the same again, then sooner
    if wait > 1e-3:
        ticks.advance(wait - 1e-3)
        assert count.take("a") is not None
    count, ticks, _ = _history(limit, gaps)  # the same again, then just then
    ticks.advance(wait + 1e-6)
    assert count.take("a") is None


# ---------------------------------------------------------------- the app's requests

SIGN_INS, REQUESTS = 3, 5


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"sign_in_per_minute": SIGN_INS, "requests_per_minute": REQUESTS}
    )


def bearer(answer: Any) -> dict[str, str]:
    return {"Authorization": f"Bearer {answer.json()['access_token']}"}


def test_sign_ins_are_limited_per_address(client: TestClient, ticks: Ticks) -> None:
    assert [client.post("/api/auth/demo").status_code for _ in range(SIGN_INS)] == [200] * 3

    refused = client.post("/api/auth/demo")

    assert refused.status_code == 429
    assert refused.headers["content-type"] == "application/problem+json"
    seconds = int(refused.headers["retry-after"])
    assert 1 <= seconds <= 2 * WINDOW
    assert refused.json() == problem(429, f"too many requests: try again in {seconds} s")
    ticks.advance(seconds)
    assert client.post("/api/auth/demo").status_code == 200


def test_each_user_is_counted_apart(client: TestClient) -> None:
    viewer = bearer(client.post("/api/auth/demo"))
    admin = bearer(
        client.post("/api/auth/login", json={"username": ADMIN, "password": ADMIN_PASSWORD})
    )

    answers = [client.get("/api/anomalies", headers=viewer).status_code for _ in range(REQUESTS)]
    assert answers == [200] * REQUESTS
    assert client.get("/api/anomalies", headers=viewer).status_code == 429
    assert client.get("/api/anomalies", headers=admin).status_code == 200


def test_without_a_token_the_address_is_counted(client: TestClient) -> None:
    answers = [client.get("/api/anomalies").status_code for _ in range(REQUESTS)]

    assert answers == [401] * REQUESTS
    assert client.get("/api/anomalies", headers={"Authorization": "Bearer nope"}).status_code == 429


def test_probes_are_not_counted(client: TestClient) -> None:
    assert {client.get("/healthz").status_code for _ in range(3 * REQUESTS)} == {200}


def test_the_websocket_is_not_counted(client: TestClient) -> None:
    token = client.post("/api/auth/demo").json()["access_token"]
    for _ in range(2 * REQUESTS):
        with client.websocket_connect("/api/ws/live") as socket:
            socket.send_json({"type": "auth", "token": token})
            assert socket.receive_json()["type"] == "ready"


def test_a_run_of_refusals_is_logged_once_and_never_the_token(
    client: TestClient, logged: Logged
) -> None:
    answer = client.post("/api/auth/demo")
    viewer, token = bearer(answer), answer.json()["access_token"]
    user_id = client.get("/api/auth/me", headers=viewer)  # under /api/auth: an address's count
    assert user_id.status_code == 200
    for _ in range(REQUESTS + 3):
        client.get("/api/anomalies", headers=viewer)

    limited = [line for line in logged.lines() if line["msg"] == "rate limited"]
    assert len(limited) == 1
    assert limited[0]["who"].startswith("user ")
    assert limited[0]["limit"] == REQUESTS
    assert token not in logged.text


def test_the_openapi_document_lists_the_429_of_every_counted_route(client: TestClient) -> None:
    paths = client.get("/api/openapi.json").json()["paths"]

    assert "429" in paths["/api/anomalies"]["get"]["responses"]
    assert "429" in paths["/api/auth/login"]["post"]["responses"]
    assert paths["/api/auth/login"]["post"]["responses"]["429"]["content"] == {
        "application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}
    }
    assert "429" not in paths["/healthz"]["get"]["responses"]
