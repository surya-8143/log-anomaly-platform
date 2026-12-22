"""Errors as problem details, RFC 9457 (ADR 0057). Every error the API answers, whatever
raised it, has the media type `application/problem+json` and one shape:

    {"type": "about:blank", "title": "Not Found", "status": 404, "detail": "no such incident"}

- `title` is the status's own name (RFC 9110's). `detail` says what happened, in words a
  person reads: the dashboard shows it. `type` is "about:blank": the status says what
  kind of problem it is (RFC 9457, section 4.2.1).
- A request that breaks a route's rules (422) also lists each problem in `errors`, as
  `{"location": "query.limit", "message": ...}`: where and what, never the value sent,
  which may be a password.
- Anything else that fails is a 500 that says nothing more; uvicorn logs what it was.
- A route's own headers stay: WWW-Authenticate on a 401, Retry-After on a 429, a cleared
  cookie on "signed out", Allow on a 405.

The OpenAPI document says the same: every error response of every route is a `Problem`,
and every route that needs a token lists its 401.
"""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

PROBLEM_JSON = "application/problem+json"
REF = "#/components/schemas/{model}"
# RFC 9110's names, where Python 3.12's HTTPStatus still has the older ones.
_TITLES = {
    413: "Content Too Large",
    416: "Range Not Satisfiable",
    422: "Unprocessable Content",
}
NOT_SIGNED_IN = "Not signed in, or the access token is not valid or has expired"


class FieldProblem(BaseModel):
    location: str = Field(description="Where: body.password, query.limit, path.fault_id, ...")
    message: str = Field(description="What is wrong there")


class Problem(BaseModel):
    """An error, as RFC 9457 describes it."""

    type: str = Field(default="about:blank", description="about:blank: the status says it")
    title: str = Field(description="The status's name: Not Found, Too Many Requests, ...")
    status: int = Field(description="The HTTP status, again")
    detail: str = Field(description="What happened, for people: the dashboard shows it")
    errors: list[FieldProblem] | None = Field(
        default=None, description="422 only: each part of the request that is not valid"
    )


def title(status: int) -> str:
    if status in _TITLES:
        return _TITLES[status]
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def problem(
    status: int,
    detail: str,
    headers: Mapping[str, str] | None = None,
    errors: list[FieldProblem] | None = None,
) -> JSONResponse:
    body = Problem(title=title(status), status=status, detail=detail, errors=errors)
    return JSONResponse(
        body.model_dump(exclude_none=True),
        status,
        headers=dict(headers or {}),
        media_type=PROBLEM_JSON,
    )


def install(app: FastAPI) -> None:
    """Makes every error of `app` a problem, in its answers and its OpenAPI document."""

    @app.exception_handler(HTTPException)
    async def refused(_: Request, exc: HTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else title(exc.status_code)
        return problem(exc.status_code, detail, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def not_valid(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            FieldProblem(location=".".join(map(str, error["loc"])), message=error["msg"])
            for error in exc.errors()
        ]
        detail = f"{errors[0].location}: {errors[0].message}" if errors else "request not valid"
        return problem(422, detail, errors=errors)  # no HTTPStatus name in both 3.12 and 3.13

    @app.exception_handler(Exception)
    async def failed(_: Request, __: Exception) -> JSONResponse:
        # Starlette raises the exception again once this is sent, so uvicorn logs it.
        return problem(HTTPStatus.INTERNAL_SERVER_ERROR, "the API failed: try again later")

    build = app.openapi

    def document() -> dict[str, Any]:
        if app.openapi_schema is None:
            _with_problems(build())  # build() keeps what it makes in app.openapi_schema
        return app.openapi_schema or {}

    app.openapi = document  # type: ignore[method-assign]


def _with_problems(document: dict[str, Any]) -> None:
    """Every error response in `document` (FastAPI's 422 too) becomes a Problem, and every
    route that needs a token lists its 401."""
    schemas: dict[str, Any] = document.setdefault("components", {}).setdefault("schemas", {})
    for fastapis in ("HTTPValidationError", "ValidationError"):
        schemas.pop(fastapis, None)
    own = Problem.model_json_schema(ref_template=REF)
    schemas.update(own.pop("$defs", {}))
    schemas["Problem"] = own
    content = {PROBLEM_JSON: {"schema": {"$ref": REF.format(model="Problem")}}}
    for path in document.get("paths", {}).values():
        for operation in path.values():
            responses: dict[str, Any] = operation.setdefault("responses", {})
            if operation.get("security"):
                responses.setdefault("401", {"description": NOT_SIGNED_IN})
            for status, response in responses.items():
                if status.isdigit() and int(status) >= 400:
                    response["content"] = content
            operation["responses"] = dict(sorted(responses.items()))
