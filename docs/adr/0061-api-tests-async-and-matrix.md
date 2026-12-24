# 61. API tests: httpx's AsyncClient where it adds, a permission matrix, requests at once, the live path end to end

- **Status:** Accepted. [ADR 0080](0080-coverage-floors.md) gave every component a coverage floor, and moved this one's into `scripts/cover.py`.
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

**Requests at once** (`test_at_once.py`): what one request at a time cannot show.

| Requests at once                   | What must happen                                                                | What makes it so                      |
| ---------------------------------- | ------------------------------------------------------------------------------- | ------------------------------------- |
| 5 refreshes with one cookie (tabs) | one gets the new token, 4 a 401 "try again"; the new token still works          | the token's row locked (`FOR UPDATE`) |
| 5 demo viewers start a fault       | one fault starts, 4 get a 429 with Retry-After of 600 s (601 with the rounding) | an advisory lock (ADR 0054)           |
| 13 requests of one user, limit 10  | exactly 10 answered, 3 refused                                                  | the limits run on the event loop      |
| 6 sign-ins                         | all signed in, at most 2 argon2 checks at a time                                | `passwords.AT_ONCE`                   |

- **Each race is forced.** At first the requests only left together. Each transaction took a few milliseconds and ended before the next reached the database, so the tests passed with the row lock or the advisory lock removed. Now the test first holds, in its own transaction, a lock every request needs: the refresh tokens' rows, or the `chaos_starts` table. It waits until Postgres shows all five waiting for a lock (`pg_stat_activity`), then lets them go at once, the worst case. Without the code's own lock, all five refreshes win, and five faults start.
- The test lets go of its lock in a `finally`. A failing test must not leave the requests waiting, or the test would never end.

**Coverage**, with branches: CI's test job measures `platform_api` in the same run as every other test (`PYTEST_ADDOPTS`), and fails below 85 %. `task api:cover` does the same on the laptop, with an HTML report. It is 96.8 % (462 tests). The rest is `__main__.py`, Alembic's `env.py` (which Alembic loads under another name), and a few error paths.

## Consequences

- A route that forgets its sign-in, opens an admin route to viewers, or accepts an expired or foreign token fails the matrix, with every mismatch named.
- Nine planted bugs were all caught. Among them: the stop route open to viewers, a router's sign-in dropped, expired tokens accepted, a route added without a row, and the feed's topics swapped.
- One bug was missed first: token checks that ignore the audience (`aud`). The matrix cannot see it, because a refresh token also lacks the access token's claims. `test_tokens.py` now signs tokens that carry both kinds' claims, so only the audience tells them apart.
- Five planted bugs in the code that runs at once were caught, each 3 times out of 3: the refresh row's lock removed, the two-tabs grace `RACE_S` at 0, the demo's advisory lock removed, the argon2 limit raised to 40, and the limit skipped. The row lock and the advisory lock went unnoticed until the races were forced.
- The forced races passed 10 runs out of 10. One assertion was wrong at first: a refused start can be told 601 s, not 600 s, because each request reads the clock as it starts.
- Starlette's warning about `httpx2` stays, since the other tests still use TestClient. When TestClient needs `httpx2`, that download is asked for then.

## Alternatives considered

- **Every HTTP test on AsyncClient.** That would rewrite 151 calls in 35 files to `async` and `await`, with no new coverage. The user chose to use it where it adds something.
- **A matrix written as one test per route and caller** (parametrized, about 150 tests). Each would build an app and a database, adding a minute to the suite. One test per caller over every route takes about 20 s and lists every mismatch for that caller.
- **The matrix's routes taken from the committed `contracts/openapi.json`.** The test app has conftest's `/probe/admin` too, and the app's own document is what is served.
