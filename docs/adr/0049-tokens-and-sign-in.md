# 49. Sign-in tokens: a short access JWT in memory, a rotating refresh JWT in a cookie

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.2 asks for JWT access and refresh tokens, two roles and a demo viewer. The accounts and passwords are ADR 0048. This ADR is how a signed-in dashboard proves who it is to every later request.

On 2026-12-22 the user chose two things:

- **Tokens:** the access token lives in the dashboard's memory and is sent as `Authorization: Bearer`. The refresh token lives in an httpOnly, SameSite=Strict cookie, is replaced at each use, and is recorded in `api.refresh_tokens`, so logout revokes it and a reused one is caught.
- **The demo:** a "Try the demo" button, `POST /auth/demo`.

Forces:

- **The dashboard is a browser app (Phase 7).** Anything a page script can read, an injected script (XSS) can steal. What it cannot read, a cross-site request can still send, unless the browser refuses.
- **Recruiters will sign in from anywhere,** so the demo must work with no password.
- **Postgres is already there,** and a lookup per refresh costs nothing at this scale.
- **One service signs and checks the tokens.** No other service needs to verify them.

## Decision

**Two JWTs, both HS256 with `JWT_SECRET`** (`tokens.py`). `JWT_SECRET` is at least 32 characters; the user makes it and puts it in `.env`.

| Token   | Lasts                                 | Claims                                                                          | Where                                                              |
| ------- | ------------------------------------- | ------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| Access  | 15 min (`ACCESS_TOKEN_MINUTES`, 1-60) | `iss`, `aud=platform-api:access`, `sub` (user ID), `name`, `role`, `iat`, `exp` | The response body; the dashboard's memory; `Authorization: Bearer` |
| Refresh | 7 days (`REFRESH_TOKEN_DAYS`, 1-30)   | `iss`, `aud=platform-api:refresh`, `sub`, `jti`, `iat`, `exp`                   | The cookie `refresh_token` only                                    |

- **One accepted form.** Reading a token accepts only HS256, so a token cannot choose `none` or another algorithm. It also requires every claim above. Each kind has its own audience, so neither is accepted as the other.
- **The access token needs no database:** its signature and expiry are enough, and it carries the role.
- **The refresh token is good only while its row says so.**

**The cookie:** `refresh_token`, `HttpOnly`, `Secure` (`COOKIE_SECURE`, default true), `SameSite=Strict`, `Path=/auth`, Max-Age the refresh lifetime.

- Page scripts cannot read it.
- Browsers send it only on same-site requests, and only to `/auth`. A cross-site page cannot make the browser refresh, so the refresh and logout routes need no CSRF token.
- Browsers count `http://127.0.0.1` and `http://localhost` as secure, so a Secure cookie works on the laptop too.

**Sign-ins and rotation** (`sessions.py`, `api.refresh_tokens`, migration 0003). A sign-in starts a _family_. The table keeps each refresh token's ID (`jti`), its family, its user, and when it was issued, expires, was replaced and was revoked. It never keeps the token. A copy of the table cannot be turned into tokens without `JWT_SECRET`.

- **Refresh** (`POST /auth/refresh`): the token must be the family's current one. It is marked replaced, and a new one in the same family goes into the cookie. The role is read again from `api.users`.
- **Reuse:** a token that was already replaced coming back means two copies exist. Both are refused, and the whole family is revoked, so the holder of the newer copy must sign in again too. The API logs it as a warning.
- **Two tabs at once:** a token replaced less than 10 s ago is refused with "refreshed by another tab: try again", and nothing is revoked. Both tabs share one cookie jar, so the slower tab finds the new cookie on its next try.
- **Logout** (`POST /auth/logout`) revokes the family and clears the cookie. A new admin password (`platform-api migrate`) revokes all the admin's families.
- Rows expired for a day are deleted at each new sign-in.

**The routes** (`auth.py`):

| Route                | Gives                                                                                                                                                  |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `POST /auth/login`   | `{access_token, token_type: bearer, expires_in, user: {username, role}}` and the cookie; 401 "wrong username or password" for every failure (ADR 0048) |
| `POST /auth/demo`    | The same, as the demo viewer, with no password; 404 with `DEMO_ENABLED=false`, and then demo refreshes stop too                                        |
| `POST /auth/refresh` | A new access token and a new cookie; 401 with the cookie cleared when it no longer works                                                               |
| `POST /auth/logout`  | 204, the cookie cleared                                                                                                                                |
| `GET /auth/me`       | `{username, role}` of the access token                                                                                                                 |

Routes after this one ask for a user with `Depends(signed_in)` (401) or `Depends(admin_only)` (403 for a viewer). A failed sign-in is logged as "sign-in refused", without the username, which may be a mistyped password.

**Password checks are bounded.** At most 2 argon2 checks run at once (`passwords.AT_ONCE`); the others wait. uvicorn runs up to 40 requests in threads, and 40 checks at 64 MiB each would need 2.5 GB.

**Run it:** `platform-api serve` (`task api:serve` on the laptop: 127.0.0.1:8150, OpenAPI at `/docs`). It refuses to start without `JWT_SECRET` (exit code 2). It needs only `DATABASE_URL`, never the owner's password or the admin's.

**In Compose** (task 6.2 (c)), profile `api` with `pipeline` for platform-db: `task up PROFILES=pipeline,api`.

- `api-migrate` runs `platform-api migrate` once, with platform-db's owner password and the admin's (256 MB).
- `platform-api` then serves on 127.0.0.1:8150, with `JWT_SECRET` from `.env` and the role's `DATABASE_URL` only (320 MB: about 80 MB of Python, plus two argon2 checks).
- Its lines are not collected for the detector.
- CI builds the image, starts both containers with a secret made for the run, signs in as the demo viewer, and prints the API's memory use.

## Consequences

- A stolen access token works until it expires, at most 15 minutes. Neither logout nor a new password stops it, because checking it touches no database. That is the price of not reading the database on every request.
- A stolen refresh cookie works until its owner refreshes next; then the reuse revokes the sign-in for both. Its theft needs more than an XSS: the cookie is httpOnly.
- An XSS can still act as the user while the page is open, with the access token in memory. Content Security Policy and escaping in the dashboard (Phase 7) stay necessary.
- Changing `JWT_SECRET` signs everyone out. Every token, of both kinds, stops verifying.
- The dashboard must refresh before the access token expires, and once on each page load, since memory starts empty. It should have one refresh in flight at a time, and retry once after "try again".
- The dashboard and the API must be on the same site (the same registrable domain) for a SameSite=Strict cookie to be sent. On the laptop, `localhost:5173` to `localhost:8150` is same-site; CORS with credentials comes with task 6.5.
- Starlette's test client warns that it wants `httpx2` instead of httpx. The tests still pass; task 6.6 moves them to httpx's AsyncClient.

## Alternatives considered

- **Both tokens in localStorage** (offered to the user). This is the simplest, but any injected script can read and send both away, and logout cannot revoke a copy.
- **A server-side session cookie and no JWT.** Revocation is instant, but there is a database read on every request, and the plan asks for JWTs.
- **An opaque random refresh token stored as a hash.** It would work just as well. A JWT refresh token carries its own expiry and signature, so a forged or expired one is refused before the database is asked, and the plan names JWTs for both.
- **RS256 or EdDSA key pairs.** These help only when other services verify tokens without being able to sign them. Here one service does both, so one shared secret is enough.
- **Revocation lists for access tokens.** They would mean a database read per request, which is what short access tokens avoid.
