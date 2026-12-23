# 76. The API's latency: the dashboard's reads at rising rates, on the flood's data

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

The second half of task 8.2 is the API's p95 latency: the time within which 95 % of its answers come. That describes the slow answers users notice, not the average.

What shapes the measurement:

- **The data.** An empty database answers everything fast. The routes read platform-db, and their default views count over the last hour (scores) or the last day (templates), so the numbers mean something only with a realistic amount of data.
- **One process.** platform-api is one uvicorn process. Its routes are plain functions, which run in a thread pool and share one pool of database connections.
- **Its own limits.** One user may send 300 requests a minute (ADR 0058). A sign-in costs one argon2 check (64 MiB, at most 2 at once, ADR 0048), and an access token lasts 15 minutes (ADR 0049).
- **The user's choices for 8.2:** its own Compose project, run after the ingestion test on what that stored; on the laptop only, never in CI.

## Decision

**The flood's data.** The API test runs in `log-anomaly-perf` after the ingestion test ([ADR 0074](0074-load-tests.md)), so platform-db holds close to a million log lines, with the minutes scored and the anomalies and incidents they raised. platform-api starts only then. Its live feed reads `logs.parsed`, so starting it earlier would add a reader to the ingestion test. `chaos-migrate` starts with it, because the drift chart and an incident's page read the chaos tables, which are empty here.

**The dashboard's reads.** `loadtest/src/api-data.ts` lists 12 routes as the dashboard asks them, with the API's defaults:

- `/api/health` and `/api/scores`;
- `/api/logs`: the newest 200 lines; a search for a rare word (about 1 % of lines) and for a common one (about 2 in 3); a trace's lines, oldest first;
- `/api/templates`, `/api/anomalies`, `/api/incidents`, and one incident;
- `/api/drift/scores` and `/api/model-events`.

Trace and incident IDs come from the stored data. A route that needs an ID nobody found is left out. `/api/models` and `/api/chaos/scenarios` ask MLflow and chaos-controller, which this stack does not run, so they would measure only a 503.

**Even shares, in turn.** Each request is the next route in the list, so every route gets the same share at every rate. No usage data says which pages are read most, and even shares give each route's p95 the same number of requests.

**An open model at rising rates.** `loadtest/src/api.ts` runs one constant-arrival-rate step per rate: 10, 25, 50, 100, 200 and 400 requests a second (all routes together), 60 s each. Requests start on time whether or not the earlier ones were answered, as many dashboards' requests would. So a slow API makes requests queue and shows in the p95. A closed model, with a fixed number of users each waiting for the last answer, would slow its own requests down and hide that. Up to 200 requests may be open at once; past that, k6 drops a request and counts it.

**One sign-in.** `setup` signs in once as the demo viewer, and every request uses that token. The whole run takes about 7 minutes, well within the token's 15. The perf project raises the per-user limit to a million requests a minute (`deploy/perf/compose.yml`). The limiter still counts every request, so its cost is measured; it only never refuses one.

**The verdict.** A rate is fast enough while every route's p95 is at most 300 ms and no request failed or was dropped. A dashboard page sends a few reads at once and draws each part as it comes. People notice waits beyond about 100 ms and lose their flow beyond about a second. 300 ms per read leaves room for a page whose reads wait for each other.

**The results.** k6 tags each request with its step and route. `test_perf.py` reads each route's p95 at each rate from the summary, with `docker stats` of platform-api, platform-db and k6 beside it. It adds an "API latency" section to `docs/results/performance.md` (the same generated page). The test fails only if the lowest rate had a failed or dropped request, or a route was never answered: then the numbers mean nothing.

## Consequences

- **The first run (2026-12-23, [results](../results/performance.md)):** platform-db held 946,536 log lines, 30 anomalies and 1 incident.
  - At 10 requests a second, 9 of the 12 routes had a p95 of 30 to 76 ms. Three did not: an incident's page took 1,862 ms, `templates` 1,016 ms, and the rare-word search 482 ms. So no rate was fast enough.
  - platform-db used 218 % of one core at 10 requests a second, and about 600 % from 25 on; platform-api used one core at most. The database is the limit, not the API's own code.
  - From 50 a second on, every route took 8 to 13 s, and k6 could start at most 32 requests a second: its 200 open requests were all waiting. The slow queries hold the database, and the quick ones wait behind them.
  - k6 itself used at most 186 of its 256 MB, with 200 requests waiting.
- **Why those three routes are slow,** from reading their queries. `EXPLAIN` confirmed it, and [ADR 0077](0077-line-counts-per-minute.md) fixed them:
  - `templates` counts each template's lines over the last day, on every request: about 946,000 lines here. A day of the shop's own traffic is about 864,000, so this is not only the flood's.
  - An incident's page counts its lines by template, and looks for sample and error lines, over the incident's whole span. This incident covered most of the flood.
  - The rare word matches thousands of lines, which are fetched and sorted to give the newest 200.
  - These are findings of the test. Fixing them is a change of its own.
- **One user's view.** All requests carry one demo viewer's token, so the per-user limiter keeps one entry, and nothing is learned about many users' sign-ins. Sign-in itself is not measured: argon2 is slow on purpose.
- **Not measured:** the live feed (`/api/ws/live`), the 429s of the real limits, nginx in front of the API (the dashboard's image), and routes that need MLflow or chaos-controller.
- **Numbers of this machine,** as for the ingestion test: they depend on the laptop, and the page says so.

## Alternatives considered

- **A database filled by a script of its own:** faster to set up, but its lines would not be the pipeline's own. The user chose to read what the ingestion test stored.
- **A closed model (a fixed number of virtual users):** each user waits for the last answer before asking again, so a slow API slows the load itself, and the p95 looks better than a dashboard would see it.
- **Shares by page (the Overview more often):** without usage data the weights would be made up, and the rarer routes would get too few requests for a steady p95.
- **Each virtual user signing in:** each sign-in is an argon2 check, at most 2 at once. That measures the hash, which is slow on purpose, not the reads.
- **Through the dashboard's nginx:** that is the path a browser takes, but it adds a proxy whose cost is not the API's. The API is measured alone; nginx only passes requests on.
