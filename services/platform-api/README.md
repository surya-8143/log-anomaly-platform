# platform-api

The platform's HTTP API for the dashboard (Phase 6). It reads what the other services
write to platform-db and keeps its own data, users first, in its own schema, `api`.

- **Its own role** (ADR 0047): it logs in as `platform_api`, which reads every schema
  (Postgres's `pg_read_all_data`) and owns `api` alone, so it cannot change logs,
  anomalies, incidents or faults, even by a bug.
- **`platform-api migrate`** connects as platform-db's owner (`ADMIN_DATABASE_URL`)
  to create or update that role, with the name and password in `DATABASE_URL`, and the
  `api` schema; then it runs the migrations as the role itself, and creates or updates
  the dashboard's admin account from `API_ADMIN_USERNAME` and `API_ADMIN_PASSWORD`.
- **Accounts** (ADR 0048): passwords are argon2id hashes (`passwords.py`); the demo
  account, `demo`, is a viewer with no password (`users.py`).
- **Sign-in** (ADR 0049): `/api/auth/login`, `/api/auth/demo`, `/api/auth/refresh`, `/api/auth/logout`,
  `/api/auth/me` (`auth.py`). A 15-minute access JWT in the body, a 7-day refresh JWT in an
  httpOnly cookie, replaced at each use (`sessions.py`). `platform-api serve` needs
  `JWT_SECRET`.
- **The dashboard's data** (ADR 0051), for any signed-in user: `/api/health` and `/api/scores`
  (`health.py`), `/api/logs` (full-text search, ADR 0052), `/api/templates`, `/api/anomalies`,
  `/api/incidents` and `/api/incidents/{id}`, and the models from MLflow's registry, `/api/models` and
  `/api/model-events` (ADR 0053). Lists
  come in keyset pages (`reading.py`). The other services' tables are described in
  `sources.py`, and a test checks them against those services' own definitions.
- **Retraining** (ADR 0108, `retraining.py`): `/api/retrainings` lists every run of the
  models' retraining, for anyone signed in. `POST /api/retrainings`, for the admin, asks for
  one: it only stores the request (`api.retraining_requests`), and a job in the cluster
  looks for it every five minutes.
- **Chaos** (ADR 0054): `/api/chaos/scenarios` and `/api/chaos/faults` for anyone signed in;
  `POST /api/chaos/faults` starts one through chaos-controller (`controller.py`, with
  `FAULT_TOKEN`): the admin any, for any length, the demo viewers at a scenario's own
  length and together at most once in 10 minutes (`api.chaos_starts`); only the admin
  stops one, `POST /api/chaos/faults/{id}/stop`.
- **The live feed** (ADR 0056): the WebSocket `/api/ws/live`. One Kafka reader per process
  (`feed.py`, `KAFKA_BROKERS`) reads `logs.parsed`, `anomalies` and `events.live` from
  the newest message. A dashboard signs in with its first message,
  `{"type": "auth", "token"}`, then subscribes to channels with filters (`live.py`) and
  gets `log`, `anomaly`, `judged` and `incident` frames. The socket closes (4401) when
  the token expires unless a newer one comes first; a dashboard that falls behind gets
  `missed`.
- **Errors** (ADR 0057): every error is an RFC 9457 problem, `application/problem+json`
  with `type`, `title`, `status` and `detail`; a 422 lists each field's problem in
  `errors` (`errors.py`). The OpenAPI document says so for every route.
- **Rate limits and CORS** (ADR 0058, `limits.py`): `/api/auth` is counted per client address
  (`SIGN_IN_PER_MINUTE`, 10), the rest per user (`REQUESTS_PER_MINUTE`, 300); past it, a
  429 with Retry-After. Pages of other origins may call the API only if `CORS_ORIGINS`
  names them (comma separated; none by default).
- **Probes and metrics** (ADR 0059): `/healthz` (the process answers) and `/readyz`
  (platform-db answers and the API's migrations are applied; also the other services'
  missing tables and the live feed's state). Prometheus metrics on a port of their own,
  `METRICS_PORT` (8151): ADR 0017's request histogram by route template, the rate limits'
  refusals and the live feed (`metrics.py`).

- **The OpenAPI document** (ADR 0060): `contracts/openapi.json`, written from the code by
  `task api:openapi` (`platform-api openapi`, `openapi.py`) and committed with the routes;
  `task lint` fails when it is out of date. The dashboard's client is generated from it.

In Compose: `task up PROFILES=pipeline,api` (`api-migrate`, then `platform-api`; image:
`Dockerfile`). Settings: `config.py`. Tests: `uv run pytest services/platform-api` (Docker running);
`task api:cover` for their coverage (CI fails below 85 %).
