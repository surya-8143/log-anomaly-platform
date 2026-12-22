"""CORS (ADR 0058): pages of the origins in CORS_ORIGINS may call the API from a browser,
with the refresh cookie; pages of any other origin may not, nor any without the setting."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from api_testing import FakeFeed
from platform_api.app import create_app
from platform_api.config import Settings

DASHBOARD = "http://localhost:5173"
ELSEWHERE = "https://elsewhere.example"
REQUESTS = 2


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"cors_origins": [DASHBOARD], "requests_per_minute": REQUESTS}
    )


def test_the_dashboards_pages_may_call_with_credentials(client: TestClient) -> None:
    answer = client.options(
        "/api/anomalies",
        headers={
            "Origin": DASHBOARD,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )

    assert answer.status_code == 200
    assert answer.headers["access-control-allow-origin"] == DASHBOARD
    assert answer.headers["access-control-allow-credentials"] == "true"
    assert "authorization" in answer.headers["access-control-allow-headers"].lower()
    assert answer.headers["access-control-max-age"] == "600"


def test_pages_of_another_origin_may_not(client: TestClient) -> None:
    asked = client.options(
        "/api/anomalies",
        headers={"Origin": ELSEWHERE, "Access-Control-Request-Method": "GET"},
    )
    answer = client.get("/healthz", headers={"Origin": ELSEWHERE})

    assert asked.status_code == 400
    assert "access-control-allow-origin" not in asked.headers
    assert "access-control-allow-origin" not in answer.headers


def test_a_method_the_api_has_no_use_for_is_not_offered(client: TestClient) -> None:
    asked = client.options(
        "/api/anomalies",
        headers={"Origin": DASHBOARD, "Access-Control-Request-Method": "DELETE"},
    )

    assert asked.status_code == 400


def test_answers_and_their_429_carry_cors(viewer: TestClient) -> None:
    for _ in range(REQUESTS):
        assert viewer.get("/api/anomalies", headers={"Origin": DASHBOARD}).status_code == 200

    refused = viewer.get("/api/anomalies", headers={"Origin": DASHBOARD})

    assert refused.status_code == 429
    assert refused.headers["access-control-allow-origin"] == DASHBOARD
    assert "retry-after" in refused.headers["access-control-expose-headers"].lower()


def test_preflights_are_not_counted(client: TestClient) -> None:
    headers = {"Origin": DASHBOARD, "Access-Control-Request-Method": "GET"}

    answers = {client.options("/api/anomalies", headers=headers).status_code for _ in range(5)}

    assert answers == {200}


def test_without_cors_origins_no_page_of_another_origin_may_call(
    settings: Settings, engine: Engine
) -> None:
    plain = settings.model_copy(update={"cors_origins": []})
    with TestClient(
        create_app(plain, engine, feed=FakeFeed()), base_url="https://testserver"
    ) as client:
        asked = client.options(
            "/api/anomalies",
            headers={"Origin": DASHBOARD, "Access-Control-Request-Method": "GET"},
        )
        answer = client.get("/healthz", headers={"Origin": DASHBOARD})

    assert "access-control-allow-origin" not in asked.headers
    assert "access-control-allow-origin" not in answer.headers
