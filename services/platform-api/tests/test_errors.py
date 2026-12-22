"""Every error is a problem, as RFC 9457 has it (ADR 0057): in the answers, whatever
raised it, and in the OpenAPI document."""

from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api_testing import problem
from platform_api import passwords

PROBLEM_JSON = "application/problem+json"


def test_a_routes_own_error_is_a_problem(viewer: TestClient) -> None:
    answer = viewer.get("/api/incidents/" + "0" * 32)

    assert answer.status_code == 404
    assert answer.headers["content-type"] == PROBLEM_JSON
    assert answer.json() == {
        "type": "about:blank",
        "title": "Not Found",
        "status": 404,
        "detail": "no such incident",
    }


def test_a_401_keeps_its_www_authenticate(client: TestClient) -> None:
    answer = client.get("/api/anomalies")

    assert (answer.status_code, answer.json()) == (401, problem(401, "not signed in"))
    assert answer.headers["content-type"] == PROBLEM_JSON
    assert answer.headers["www-authenticate"] == "Bearer"


def test_signed_out_keeps_the_cleared_cookie(client: TestClient) -> None:
    answer = client.post("/api/auth/refresh", headers={"Cookie": "refresh_token=not-a-token"})

    assert (answer.status_code, answer.json()) == (401, problem(401, "signed out"))
    assert "max-age=0" in answer.headers["set-cookie"].lower()


def test_a_request_not_valid_lists_each_problem(viewer: TestClient) -> None:
    answer = viewer.get("/api/anomalies", params={"limit": 0, "kind": "nope"})

    assert answer.status_code == 422
    assert answer.headers["content-type"] == PROBLEM_JSON
    body = answer.json()
    assert sorted(error["location"] for error in body["errors"]) == ["query.kind", "query.limit"]
    first = body["errors"][0]
    assert body["detail"] == f"{first['location']}: {first['message']}"
    assert {key: body[key] for key in ("type", "title", "status")} == {
        "type": "about:blank",
        "title": "Unprocessable Content",
        "status": 422,
    }


def test_a_problem_never_holds_the_value_sent(client: TestClient) -> None:
    password = "a-password-far-too-long-" * passwords.MAX_LENGTH

    answer = client.post("/api/auth/login", json={"username": "admin", "password": password})

    assert answer.status_code == 422
    assert [error["location"] for error in answer.json()["errors"]] == ["body.password"]
    assert "a-password-far-too-long-" not in answer.text


def test_a_body_that_is_not_json_is_a_problem(client: TestClient) -> None:
    answer = client.post(
        "/api/auth/login", content=b'{"username": ', headers={"content-type": "application/json"}
    )

    assert answer.status_code == 422
    assert answer.json()["errors"][0]["message"] == "JSON decode error"


@pytest.mark.parametrize(
    ("method", "path", "status", "detail"),
    [
        ("GET", "/no-such-route", 404, "Not Found"),
        ("DELETE", "/healthz", 405, "Method Not Allowed"),
    ],
)
def test_starlettes_own_errors_are_problems(
    client: TestClient, method: str, path: str, status: int, detail: str
) -> None:
    answer = client.request(method, path)

    assert (answer.status_code, answer.json()) == (status, problem(status, detail))
    assert answer.headers["content-type"] == PROBLEM_JSON


def test_a_failure_is_a_500_that_says_nothing_more(client: TestClient) -> None:
    app = cast(FastAPI, client.app)

    @app.get("/probe/fails")
    def fails() -> None:
        raise RuntimeError("SELECT secret FROM somewhere")

    with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as plain:
        answer = plain.get("/probe/fails")

    assert (answer.status_code, answer.json()) == (
        500,
        problem(500, "the API failed: try again later"),
    )
    assert "secret" not in answer.text


# ---------------------------------------------------------------- the OpenAPI document


def _operations(document: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [
        (f"{method.upper()} {path}", operation)
        for path, operations in document["paths"].items()
        for method, operation in operations.items()
    ]


def test_the_openapi_document_says_every_error_is_a_problem(client: TestClient) -> None:
    document = client.get("/api/openapi.json").json()

    schemas = document["components"]["schemas"]
    assert {"Problem", "FieldProblem"} <= set(schemas)
    assert not {"HTTPValidationError", "ValidationError"} & set(schemas)
    errors = [
        (name, status, response)
        for name, operation in _operations(document)
        for status, response in operation["responses"].items()
        if int(status) >= 400
    ]
    assert len(errors) > 20
    for name, status, response in errors:
        assert response["content"] == {
            PROBLEM_JSON: {"schema": {"$ref": "#/components/schemas/Problem"}}
        }, (name, status)


def test_the_openapi_document_lists_the_401_of_every_route_needing_a_token(
    client: TestClient,
) -> None:
    document = client.get("/api/openapi.json").json()

    operations = dict(_operations(document))
    needing = {name for name, operation in operations.items() if operation.get("security")}
    assert {
        "GET /api/anomalies",
        "GET /api/chaos/faults",
        "POST /api/chaos/faults",
        "GET /api/auth/me",
    } <= needing
    for name in needing:
        assert "401" in operations[name]["responses"], name
    for name in ("GET /healthz", "POST /api/auth/demo"):
        assert "401" not in operations[name]["responses"], name
    assert list(operations["POST /api/chaos/faults/{fault_id}/stop"]["responses"]) == [
        "200",
        "401",
        "403",
        "404",
        "409",
        "422",
        "429",
        "503",
    ]
