# 57. The API's errors as problem details (RFC 9457)

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.5 asks for structured errors: one shape for every error the API answers, so the dashboard (Phase 7) handles all of them the same way.

Until now the API answered errors in FastAPI's default shapes:

- `HTTPException` gives `{"detail": "no such incident"}`.
- A request that breaks a route's rules gives a 422 with `detail` as a list of objects. Each object holds `loc`, `msg`, `type` and `input`, the value sent. In a sign-in, that value can be the password.
- An unexpected exception gives a plain-text `Internal Server Error`.

So the dashboard would need three ways to read an error, and the OpenAPI document described only the 422.

On 2026-12-22 the user chose RFC 9457, "Problem Details for HTTP APIs", over keeping FastAPI's `detail` with a `code` added.

## Decision

**Every error is a problem** (`errors.py`), with the media type `application/problem+json`:

```json
{ "type": "about:blank", "title": "Not Found", "status": 404, "detail": "no such incident" }
```

- `title` is the status's name, as RFC 9110 spells it. Python 3.12 still has older names for 413, 416 and 422, so `errors.py` names those three itself. The image runs 3.12, and 3.13 would otherwise change the titles.
- `detail` says what happened, in words for a person. It is the same text as before, in the same member, so the dashboard shows it as it is.
- `type` is `about:blank`: the status says what kind of problem it is (RFC 9457, section 4.2.1). A route whose errors need telling apart beyond the status can get its own type later. None does yet: the dashboard can act on the status, and show `detail`.

**Three handlers** make sure nothing answers in another shape:

- **`HTTPException`**: the routes' own errors, and Starlette's 404 and 405. The handler is registered for Starlette's class, which FastAPI's extends. The exception's headers stay:
  - `WWW-Authenticate` on a 401;
  - the cleared cookie on "signed out";
  - `Retry-After` on the demo's 429;
  - `Allow` on a 405.
- **`RequestValidationError`** (422). It lists each problem in `errors` as `{"location": "query.limit", "message": ...}`. `detail` repeats the first one, for a person. The value sent is never echoed back, since it may be a password. A test sends one and looks for it in the answer.
- **Any other exception** gives a 500 with `detail` "the API failed: try again later", and nothing about the cause. Starlette raises the exception again once the answer is sent, so uvicorn logs it with its traceback.

**The OpenAPI document says the same.** `install` wraps `app.openapi`:

- Every error response of every route (FastAPI's own 422 too) is a `Problem` under `application/problem+json`.
- Every route that takes the bearer token lists its 401. FastAPI marks such routes with `security`.
- FastAPI's `HTTPValidationError` and `ValidationError` schemas go away.
- The routes now list the errors they can answer: the 401 of the sign-in routes, 404 and 503 for the demo, 403 and 503 for stopping a fault. The rest were listed already.

The exported document (6.5) and the dashboard's typed client (7.1) get the errors from there.

## Consequences

- The dashboard reads one shape: `status`, then `detail` to show. On a 422 it can mark each field from `errors`.
- The bodies of every error changed. The API has no client yet, so nothing else had to change; the tests now build the expected bodies with `api_testing.problem`.
- The WebSocket is unaffected: it has its own `error` frames and close codes (ADR 0056).
- `test_errors.py` checks:
  - a route's error, a 401 and its header, and "signed out" with its cookie;
  - a 422 with its list, a body that is not JSON, and a password that is never echoed;
  - Starlette's 404 and 405;
  - a 500 that hides its cause;
  - the OpenAPI document.

  Ten planted bugs were all caught. The first version of one bug made the app fail at start-up instead of skipping the 500 handler; planted again so the handler was just not registered, it was caught.

## Alternatives considered

- **Keep FastAPI's `detail` and add a `code`.** A smaller change, but not a standard, and the 422 would still differ from the others. The user chose the standard.
- **A `type` URI for each kind of error from the start**, such as `/problems/rate-limited`. Nothing reads them yet, and each one would be a page to keep. RFC 9457 allows adding them later without breaking clients that read `status`.
- **Keep the value sent in the 422, as FastAPI does.** Useful for debugging, but a password or a token can come back in the answer, and so into browser tools and logs.
