# 61. API tests: httpx's AsyncClient where it adds, a permission matrix, the live path end to end

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.6 asks for the API's tests: httpx's AsyncClient, Testcontainers, a permission-matrix test, a WebSocket test, and coverage of 85 % or more. Its done-when: every endpoint is tested and the WebSocket streams live events.

When it started, most of that was there:

- 441 tests, with real Postgres and Redpanda (Testcontainers), and 97 % coverage with branches.
- The database's permission matrix (`test_access.py`: what the API's role may read and write).
- WebSocket tests (`test_live.py`, and `test_live_server.py` over a real socket).

Three things were not:

- **The endpoints' permission matrix.** Each router's tests check their own routes' sign-in, but nothing checks every route against every kind of caller. Nothing makes a new route say who may call it.
- **The live path end to end.** The Kafka reader was tested against Redpanda, and the WebSocket against a fake feed, but never the two together.
- **httpx's AsyncClient.** Every HTTP test used Starlette's TestClient. It is synchronous: it runs the app in a thread of its own, one request at a time, so no test can send two requests at once. Starlette now also warns that it will need another package, `httpx2`.

On 2026-12-22 the user chose AsyncClient where it adds something: new tests use it, and the other tests keep TestClient.

## Decision

**The `asgi` fixture** (conftest): httpx's `AsyncClient` over `ASGITransport`, on the test's own event loop.

- The app's start-up and shut-down run around the test (`app.router.lifespan_context`), as uvicorn runs them.
- HTTPS, like `client`, so the Secure refresh cookie is kept.
- The tests are `@pytest.mark.anyio`, run by anyio's pytest plugin, which comes with anyio (already installed), on asyncio (`anyio_backend`). No new package.
- `client` and `asgi` share the `app` fixture, the same app with the same fakes; a test uses one of them.
- httpx cannot open WebSockets, so the WebSocket tests stay on `client`.

**The permission matrix** (`test_permissions.py`):

- `ROUTES` names every route with who may call it and what it answers a caller it lets in:

  | Access             | Routes                                                                              |
  | ------------------ | ----------------------------------------------------------------------------------- |
  | anyone             | `/healthz`, `/readyz`, `/auth/login`, `/auth/demo`, `/auth/logout`                  |
  | the refresh cookie | `/auth/refresh`                                                                     |
  | anyone signed in   | `/auth/me`, the reads, `/chaos/scenarios`, `/chaos/faults` (both; the demo's limit) |
  | admins only        | `/chaos/faults/{id}/stop` (and conftest's `/probe/admin`)                           |

- Each of seven callers calls every route:
  - nobody;
  - a malformed token;
  - a token signed with another key;
  - an expired token;
  - a refresh token sent as the access token;
  - the demo viewer;
  - the admin.

  Each gets exactly the status the table says: what the route answers, a 401 problem with `WWW-Authenticate: Bearer`, or a 403. All mismatches are listed at once.

- **The table must name every route in the app's OpenAPI document**, no more and no fewer. A new route fails this test until it is added with its access, so every endpoint is tested.
- The same seven callers sign in to `/ws/live`: the viewer and the admin get `ready`, the others a 4401 close. Nobody sends nothing, and `LIVE_SIGN_IN_S` runs out.

**The live path end to end** (`test_live_server.py`):

- The real server runs on a free port with its own Kafka reader, on topics of their own of the session's Redpanda.
- It waits until `/readyz` says the feed is `reading`. A dashboard signs in over a real socket and subscribes to the three channels.
- A log line, an anomaly and an incident event produced to Redpanda arrive as `log`, `anomaly` and `incident` frames.
- The shared helpers moved to `api_testing.py`: `Topics`, `produce`, `example_bytes`. The `topics` fixture moved to conftest.

## Consequences

- A route that forgets its sign-in, opens an admin route to viewers, or accepts an expired or foreign token fails the matrix, with every mismatch named.
- Nine planted bugs were all caught. Among them: the stop route open to viewers, a router's sign-in dropped, expired tokens accepted, a route added without a row, and the feed's topics swapped.
- One bug was missed first: token checks that ignore the audience (`aud`). The matrix cannot see it, because a refresh token also lacks the access token's claims. `test_tokens.py` now signs tokens that carry both kinds' claims, so only the audience tells them apart.
- Starlette's warning about `httpx2` stays, since the other tests still use TestClient. When TestClient needs `httpx2`, that download is asked for then.

## Alternatives considered

- **Every HTTP test on AsyncClient.** That would rewrite 151 calls in 35 files to `async` and `await`, with no new coverage. The user chose to use it where it adds something.
- **A matrix written as one test per route and caller** (parametrized, about 150 tests). Each would build an app and a database, adding a minute to the suite. One test per caller over every route takes about 20 s and lists every mismatch for that caller.
- **The matrix's routes taken from the committed `contracts/openapi.json`.** The test app has conftest's `/probe/admin` too, and the app's own document is what is served.
