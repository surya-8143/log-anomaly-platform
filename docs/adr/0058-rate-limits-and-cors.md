# 58. Rate limits in the API, and CORS by allow-list

- **Status:** Accepted. [ADR 0098](0098-the-way-in-from-the-internet.md): how a visitor's own address reaches the API on the internet.
- **Date:** 2026-12-22

## Context

Task 6.5 asks for rate limiting and CORS. The API will be on the internet in Phase 11, with a "Try the demo" button that anyone can press.

- **Rate limits.** Without them, nothing stops a script from:
  - guessing the admin's password: each try costs it one argon2 check, but it can try for ever;
  - taking demo tokens by the thousand;
  - asking for a heavy read, such as a week of `/scores`, as fast as the network allows.

  Each sign-in costs one argon2 check of 64 MiB (ADR 0048), at most 2 at once (ADR 0049), so a flood of sign-ins also keeps others from signing in.

- **CORS.** A browser lets a page call another origin's API only if that API says so. The dashboard will be served from the API's own origin in production (nginx, Phase 7). In development it runs on Vite's dev server, `http://localhost:5173`, which is another origin than the API's, `http://127.0.0.1:8150`.

On 2026-12-22 the user chose to build the rate limits into the API, in memory, per address on `/auth` and per user elsewhere, rather than add slowapi and its two dependencies.

## Decision

**What is counted** (`limits.py`, `RateLimits`, a plain ASGI middleware):

| Requests                                     | Counted per          | At most, a minute (setting) |
| -------------------------------------------- | -------------------- | --------------------------- |
| `/auth/...`: sign-in, the demo, refresh, me  | the client's address | 10 (`SIGN_IN_PER_MINUTE`)   |
| any other, with a good access token          | the user             | 300 (`REQUESTS_PER_MINUTE`) |
| any other, without a token or with a bad one | the client's address | 300 (`REQUESTS_PER_MINUTE`) |

Some requests are not counted:

- `/healthz`, `/readyz` and `/metrics`: probes and Prometheus ask on their own schedule.
- CORS preflights: the CORS middleware answers them before the count.
- The WebSocket, which has its own limits (ADR 0056).

A refused request is not counted either, so asking again sooner does not push the next chance further away.

Past the limit, the answer is a 429 problem (ADR 0057) with `Retry-After` in whole seconds: "too many requests: try again in 20 s". The first refusal of a run is logged ("rate limited", with the address or the user's ID), not each one, so a flood does not flood the log too.

**The count** (`Limiter`) is a sliding window of one minute, estimated from two fixed minutes:

- this minute's requests;
- plus last minute's, weighted by how much of the sliding window still covers it.

The request is counted if that estimate plus one stays within the limit. It is the method Cloudflare described for its own limits. It assumes last minute's requests were spread evenly, so it can be a little early or late against an exact window, and never by more than a minute.

- **Memory:** three numbers per key, whatever its rate. An exact window would keep a time per request: up to 300 per address, which a flood of addresses could make many megabytes. Past 50,000 keys, the least recently used is forgotten.
- **Retry-After is exact** for the estimate: the time at which the next request would count, if none is asked for meanwhile. A Hypothesis test checks this on random histories: refused just before, counted just after.
- **The counts are this process's own.** One API process serves the dashboards, in Compose and in k3s, and a restart starts the counts afresh. More processes would need a shared store (Redis), each with its own share of the limit.

**The client's address** is uvicorn's. Behind a proxy (Traefik in Phase 11), every request comes from the proxy's address. Then `FORWARDED_ALLOW_IPS` names the proxy, and uvicorn takes the client's address from `X-Forwarded-For`; uvicorn reads that setting itself. In Compose, requests from the laptop come through Docker's gateway and share one address, which is fine for one person.

**CORS by allow-list** (`CORS_ORIGINS`, comma separated, empty by default):

- Empty, no CORS headers are sent: only the API's own origin's pages can read its answers. Production needs nothing more.
- Each origin named may call with credentials, the refresh cookie, which `SameSite=Strict` still keeps to the same site. It may use `GET` and `POST`, with `Authorization` and `Content-Type`, read `Retry-After`, and keep a preflight's answer 10 minutes.
- `*` is refused by the settings, as is anything but `scheme://host[:port]`. A wildcard with credentials would let any page on the internet call the API as its signed-in visitor: Starlette sends back each request's own origin in that case.
- The CORS middleware is outside the rate limits, so a 429 carries CORS headers too. Otherwise the dashboard's page could not read why it was refused.

**The OpenAPI document** lists the 429 of every counted route. `limits.install` runs before `errors.install`, so the 429s become problems like the other errors.

## Consequences

- A password-guessing script gets 10 tries a minute from one address. The demo gives at most 10 sign-ins a minute to each address.
- A dashboard tab polls well under 300 requests a minute: a few panels every 10 to 30 s. Several tabs of one user share that, and the demo viewers are one user, so they share it too. If many people try the demo at once they may be refused for a few seconds. `REQUESTS_PER_MINUTE` raises it if that happens.
- The other tests run with limits of a million (conftest); `test_limits.py` and `test_cors.py` lower them. Rate-limit tests move a still clock, `api_testing.Ticks`, which `create_app` takes as `ticks`.
- Fifteen planted bugs were all caught. Among them: refused requests counted, the fade left out of Retry-After, keys never forgotten, `/auth` counted per user, the WebSocket or probes counted, every refusal logged, CORS inside the limits, no credentials, and `*` allowed.

## Alternatives considered

- **slowapi** (with limits and Deprecated, about 98 KB). Well known, with Redis storage built in. But it needs a `Request` parameter on every route, and its decorators hide what is counted. The user chose the built-in limits.
- **An exact sliding log** (a time per request). Exact, but its memory grows with the rate, and a flood can make it large.
- **Fixed one-minute windows.** The simplest, but a client can send twice its limit around a minute's edge.
- **Limits in the proxy (Traefik's rateLimit middleware) instead.** Traefik comes only in Phase 11, and it counts by address only: it cannot count per user. It can be added there as an outer guard.
- **CORS for any origin, or none at all.** Any origin, with credentials, is a hole. None at all would force the dashboard's development through Vite's proxy, which stays possible: with `CORS_ORIGINS` empty nothing changes.
