# 59. Readiness, and the API's metrics on a port of their own

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.5 asks for `/readyz` and `/metrics`.

- **`/healthz`** only says that the process answers (liveness). That is enough to know whether to restart it, not whether it can serve. With platform-db down, or before `migrate` has run, every route fails, yet `/healthz` says ok. Compose's healthcheck used `/healthz`, so `docker compose up --wait` (CI's smoke test) took an API that could not sign anyone in as healthy. k3s (Phase 10) will need a readiness probe too.
- **Metrics.** The other services already have Prometheus metrics: the shop's at `/metrics` on each service's own API port (ADR 0017); log-ingestor's, the detector's and the correlator's on a port of their own, as they have no API. The API had none. Prometheus and Grafana come in Phase 10, and their dashboards will read these.
- **The API's port will be public** (Phase 11, through Traefik). The metrics tell which routes are used and how often they fail. That is not secret, but nobody on the internet needs it.

## Decision

**`/readyz`** (`ready.py`, not counted by the rate limits): ready when both of these hold:

1. **platform-db answers** as the API's role, within 5 s to connect and 2 s per query (`connect_timeout`, `statement_timeout`).
2. **The API's own migrations are all applied:** `api.alembic_version` holds the head of the code's Alembic scripts. Otherwise the routes reading `api` tables would fail. An image newer than the database fails this until `migrate` runs.

Ready, it answers 200 with what else it found:

```json
{ "status": "ready", "migrations": "0004", "missing_tables": [], "live_feed": "reading" }
```

- `missing_tables`: the other services' tables the API reads (`sources.py`) that are not there yet, as `schema.name`. They are shown, not required. Each service creates its own tables when its profile starts, and the API starts with only the pipeline. Only the routes reading those tables fail: `/incidents` without the correlator, and so on.
- `live_feed`: `reading` once the Kafka reader reads all its topics, `waiting` before. Not required either: the REST routes work without Redpanda.

Not ready, it answers a 503 problem (ADR 0057), "not ready: platform-db not reachable" or "not ready: the API's migrations are at 0003, not 0004: run migrate". The reason never holds the database's address or its error's text, which can name the role and host. The class of that error is logged.

Compose's healthcheck now asks `/readyz`, so `docker compose up --wait` waits until the API can serve. `/healthz` stays the liveness check.

**`/metrics`** on `METRICS_PORT` (8151), not on the API's port:

- `prometheus_client.start_http_server`, a thread of its own, started by `platform-api serve` before the server and stopped after it, as the detector, the correlator and log-ingestor do. A port that is taken stops the start (exit 1), as the API's own port does.
- Compose publishes it on `127.0.0.1:8151` only. In Phase 11 Traefik routes the API's port alone, so the metrics stay inside the cluster, where Prometheus scrapes them.

**What is measured** (`metrics.py`):

| Metric                                                             | What                                                                        |
| ------------------------------------------------------------------ | --------------------------------------------------------------------------- |
| `http_server_request_duration_seconds{method, route, status_code}` | ADR 0017's histogram: every HTTP request, its rate, errors and duration     |
| `platform_api_rate_limited_total{limit}`                           | refusals by the rate limits (ADR 0058): `sign_in` or `requests`             |
| `platform_api_live_dashboards`                                     | dashboards connected to `/ws/live` now                                      |
| `platform_api_live_messages_total{channel, outcome}`               | messages the live feed read: `framed`, `skipped` (not for people), `broken` |
| `platform_api_live_missed_frames_total`                            | frames dropped for dashboards too far behind                                |

- **The request histogram is ADR 0017's**: same name, labels and buckets as the shop's, so one RED query and one Grafana panel read every service, told apart by Prometheus's `job` label.
- **`route` is the route template**, `/incidents/{incident_id}`, never the path. A plain ASGI middleware (`RequestMetrics`) reads the route that routing leaves in the request's scope, `scope["route"]`, after the answer. A request no route answered has an empty `route`: a 404 for a made-up path, and a rate limit's 429, refused before routing. Their status code tells them apart, and `platform_api_rate_limited_total` says which limit refused. A method that is not standard counts as `_OTHER`. So no request, however made up, can add a time series.
- **Outside the rate limits**, so their 429s are measured. Inside CORS, so preflights are not.
- **A request that fails is a 500**, measured even if an exception escapes. The WebSocket is not an HTTP request and is not measured there; the live feed's own metrics cover it.

## Consequences

- `docker compose up --wait platform-api` returns once the API can serve, and CI's smoke test now asks `/readyz` and checks that `/metrics` on 8151 has the request histogram.
- A dashboard behind on the live feed shows as missed frames, and a producer breaking its contract shows as `broken` messages, without reading the logs.
- The metrics are in the process's default registry, so the tests read them with `REGISTRY.get_sample_value` and compare before and after.
- Twenty planted bugs were all caught. Among them: a failure counted as 200, the path as the label, the WebSocket measured, made-up methods kept, the limits' refusals or the live feed not counted, readiness without the migrations' check, missing tables not listed, and the live feed always `reading`.

## Alternatives considered

- **`/metrics` on the API's port**, as the shop does. One port fewer, but in Phase 11 Traefik would have to block the path, and a mistake there would publish it. A port of its own cannot be routed by mistake.
- **prometheus-fastapi-instrumentator.** A dependency to do what forty lines do. It names its metrics its own way, unlike ADR 0017's.
- **The route template found before routing**, by matching the paths again. That would also name the route of a 429. But FastAPI 0.168 keeps each included router as one entry, so matching means using its private parts. `scope["route"]` is what Starlette and FastAPI set for this purpose.
- **Ready only when every table the API reads exists.** Then the API would be "not ready" until the detector and the correlator had run once, though most of its routes work.
- **Ready only when the live feed reads.** Then a Redpanda restart would take the whole API out of service, REST routes included.
