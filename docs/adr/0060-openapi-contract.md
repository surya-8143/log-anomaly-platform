# 60. The API's OpenAPI document, kept in contracts/

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.5 asks for the OpenAPI document in `contracts/openapi.json`. FastAPI builds it from the code: each route, its parameters, its answers and their errors (ADR 0057). It serves it at `/openapi.json`, and `/docs` shows it.

In Phase 7 the dashboard's typed client is generated from it. The dashboard needs the document when it is built and when its types are checked, without a running API and without Python.

The message contracts in `contracts/` go one way: a JSON Schema written by hand, then code generated from it (ADR 0027). The API's document goes the other way: the code comes first.

## Decision

- **`platform-api openapi`** (`task api:openapi`) writes the document to `contracts/openapi.json`. It is committed, and changes with the routes in the same PR. A reviewer then sees what the dashboard will see.
- **`platform-api openapi --check`** fails (exit 1, "run `task api:openapi`") when the file is not exactly what the code makes. It runs in `task lint:contracts`, next to the check of the code generated from the schemas, so `task lint` and CI's lint job run it.
- **Made from the code alone** (`openapi.py`):
  - The settings are their defaults, never the environment's. `task` puts `.env` into the environment, and the laptop's settings must not change the file, or stop it from being written: a value the API would refuse, such as `CORS_ORIGINS=*`, still lets the document be written and checked. No setting changes the document today; reading none keeps it so.
  - The app is only built, never started, so nothing is connected to. It still needs a signing key, so the command makes a random one, which never reaches the document.
  - No setting's value is in the document: no address, port or password. A test checks this.
- **Kept byte for byte:** JSON indented by 2, UTF-8, LF, one newline at the end, so Windows and Linux write the same file. Prettier skips it (`.prettierignore`), as it skips other generated files: it would fold short arrays onto one line, and the check would then fail.
- **What is not in it:**
  - The WebSocket `/ws/live`: OpenAPI does not describe WebSockets. Its frames are ADR 0056's, and the incident events' JSON Schema (`events.live`).
  - `/metrics`, served on its own port (ADR 0059).

## Consequences

- A change to a route, a model or an error fails CI's lint until the document is written again. The new document is then part of the diff.
- Phase 7 generates the dashboard's client from a committed file, so the dashboard's build needs neither Python nor a running API.
- Six planted bugs were all caught: settings read from the environment, no newline at the end, CRLF line endings, a check that passes on a stale file or on a missing one, and a check that rewrites the file.

## Alternatives considered

- **Fetch `/openapi.json` from a running API when the dashboard is built.** No file to keep up to date, but then the dashboard's build needs the API and platform-db running, and a route change would never show in a review.
- **Write the document by hand first (contract-first), then the code.** That is right for the messages, where several services in three languages share one shape. Only the dashboard calls the API, and FastAPI's document is exact for the code it comes from.
- **Check it with a pytest test instead of lint.** It would work as well. But `task lint:contracts` is already where the repo checks generated files.
