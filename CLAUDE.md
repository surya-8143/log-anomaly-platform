# CLAUDE.md

Guidance for Claude Code in this repository. Read it at the start of every chat.

## Project

**Log Anomaly Detection Platform (AIOps):** a mini "Datadog with ML", built as a resume portfolio project.

- A demo shop (Node, Python, Go) writes JSON logs.
- OpenTelemetry and Redpanda collect them; Drain3 parses them into templates.
- Models the user trained themselves (PCA, Isolation Forest, DeepLog, LogBERT-lite, served with ONNX Runtime) detect anomalies.
- Incidents appear in a React dashboard and as Discord alerts.
- A chaos controller injects faults to prove the detection works.

The full plan, with phases and checkboxes, is in [docs/PLAN.md](docs/PLAN.md). Before working, find the current phase and task there.

## Ground rules

- **Teach mode:**
  - Before each task, explain what will be built and why, in plain words.
  - After it, summarize what was built, how to run it, and what to look at.
  - Significant choices get an ADR (Architecture Decision Record) in `docs/adr/` (copy `docs/adr/template.md`).
- **End of every phase:** ask the user the phase's _explain-back_ questions. Give them a _your turn_ exercise that **the user writes themselves**; Claude reviews it but does not write it.
- **$0 rule:** never add a paid service. Never use an external LLM API as "the ML". Check current free-tier terms before relying on one.
- **Ask before downloading anything** (name, source, size).
- **Never handle the user's passwords, card details, API keys or tokens.** The user creates accounts and enters secrets themselves.
- **Secrets:** `.env` stays gitignored; `.env.example` is committed.
- **Git workflow:** small feature branches and PRs, conventional commits, and tests with every feature. Never commit secrets.
- **Windows host:**
  - Every command goes through `Taskfile.yml`, so it works in PowerShell.
  - Helper scripts are written in Python, not bash.
  - Line endings are LF (`.gitattributes`).
- **RAM budget:**
  - Docker Desktop is capped at 8 GB in `%UserProfile%\.wslconfig`.
  - The default local stack should stay under about 6 GB; heavier parts go behind Compose profiles.
- **Python dependencies:** torch is only in `ml[train]`. Services use **onnxruntime** only, which keeps their images small.

## Machine

Windows 11, i5-1235U (12 threads), 16 GB RAM, Intel Iris Xe (**no CUDA GPU**). GPU training runs on Kaggle Notebooks (Colab for quick experiments).

## Commands

Run everything through Task (`task --list` shows all tasks):

| Command         | What it does                                                                                            |
| --------------- | ------------------------------------------------------------------------------------------------------- |
| `task setup`    | Install Python, Node and Go dependencies, the git hooks, `.env`                                         |
| `task lint`     | ruff + mypy, ESLint + tsc + Prettier, golangci-lint                                                     |
| `task format`   | Auto-fix formatting (ruff format, Prettier, gofmt)                                                      |
| `task test`     | pytest, Vitest, go test                                                                                 |
| `task test:e2e` | The end-to-end test (ADR 0045): a fault in a separate Compose stack must open an incident (about 8 min) |
| `task up`       | Start the local Docker stack (`task up PROFILES=shop,pipeline`)                                         |
| `task down`     | Stop the local stack                                                                                    |

Local settings live in `.env` (gitignored, made from `.env.example`); Task and Compose read it.

Demo shop (Phase 3) on ports 8100-8102 (3000 and 8001 are taken by other projects' containers). Settings come from environment variables (each service's `config` file). Either the whole shop runs in Compose, or single services run on the host with `task shop:*`; not both, as they use the same ports.

| Command                   | What it does                                                                                                               |
| ------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| `task up PROFILES=shop`   | The whole shop in Docker: database, Toxiproxy, migration, 3 services, k6 traffic (ADR 0020)                                |
| `task shop:storefront`    | Run shop-storefront on http://127.0.0.1:8100, restart on changes                                                           |
| `task shop:orders`        | Migrate orders-db, then run shop-orders on http://127.0.0.1:8101 (needs `docker compose up -d --wait orders-db toxiproxy`) |
| `task shop:payments`      | Run shop-payments on http://127.0.0.1:8102 (fake payments)                                                                 |
| `task shop:traffic`       | Simulated shoppers (k6): a day every hour, for 24 h (ADR 0019)                                                             |
| `task shop:traffic-smoke` | Every shopping journey 10 times, fast; fails if the shop misbehaves                                                        |
| `task shop:cover`         | The shop's tests with coverage: a summary per service, HTML in each `services/shop-*/coverage/` (ADR 0022)                 |

Log pipeline (Phase 4), Compose profile `pipeline` (ADR 0023). Kafka is `redpanda:9092` for containers and `127.0.0.1:19092` for programs on the laptop; Redpanda Console is on http://127.0.0.1:8085 (8080 is taken). platform-db (Postgres) is on `127.0.0.1:5434`, log-ingestor's metrics on http://127.0.0.1:8110/metrics.

| Command                     | What it does                                                                                                                           |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `task up PROFILES=pipeline` | Redpanda, the init job that creates or updates the topics, Redpanda Console, the OpenTelemetry Collector, platform-db and log-ingestor |
| `task pipeline:topics`      | List the topics and their partitions                                                                                                   |
| `task pipeline:ingestor`    | Migrate platform-db, then run log-ingestor on the laptop (stop its container first: `docker compose stop log-ingestor`)                |
| `task pipeline:psql`        | A SQL prompt in platform-db (`log_events`, `log_templates`, `parser_state`)                                                            |
| `task contracts:generate`   | Write the Pydantic models and TypeScript types from `contracts/*.schema.json` (`task lint` fails if they are out of date)              |

Chaos (Phase 5), Compose profile `chaos` (ADR 0030): chaos-controller on http://127.0.0.1:8120. It needs `FAULT_TOKEN` in `.env` (the user sets it), and the shop and pipeline running.

| Command                                | What it does                                                                           |
| -------------------------------------- | -------------------------------------------------------------------------------------- |
| `task up PROFILES=shop,pipeline,chaos` | The shop, the pipeline, `chaos-migrate` (its tables) and chaos-controller              |
| `task chaos -- db_outage`              | Start a named fault (`--duration 30` to choose its length, `--wait` to wait)           |
| `task chaos:scenarios`                 | The named faults, their targets and default lengths                                    |
| `task chaos:faults`                    | The latest faults with their ground-truth windows (`chaos.faults` in platform-db)      |
| `task chaos:stop`                      | Heal the running fault now                                                             |
| `task chaos:campaign -- --wait`        | A campaign: random faults from a seed with quiet gaps (default 6, about an hour)       |
| `task chaos:campaigns`                 | The latest campaigns and how they ended                                                |
| `task chaos:campaign-stop`             | End the running campaign now, healing its fault                                        |
| `task chaos:eval`                      | How well the latest ended campaign was caught (ADR 0043): `docs/results/chaos-eval.md` |

Detector (Phase 5), Compose profile `detector` (ADR 0035-0038): metrics on http://127.0.0.1:8130/metrics. It needs the pipeline and MLflow running (profiles `pipeline`, `ml`), with both models registered (`task ml:train-shop`, then `task ml:register-shop`). The incident correlator (ADR 0041) runs in the same profile, metrics on http://127.0.0.1:8140/metrics.

| Command                                      | What it does                                                                                                |
| -------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `task up PROFILES=shop,pipeline,ml,detector` | The shop, the pipeline, MLflow, the detector and the correlator, each after its migration job               |
| `task detector:run`                          | Migrate, then run the detector on this machine (stop its container first: `docker compose stop detector`)   |
| `task detector:anomalies`                    | The latest anomalies it found (`detector.anomalies` in platform-db)                                         |
| `task detector:model-events`                 | What it ran: each load, swap, refused version and fallback to the cache (`detector.model_events`, ADR 0046) |
| `task correlator:run`                        | Migrate, then run the correlator on this machine (stop its container first)                                 |
| `task correlator:incidents`                  | The latest incidents (`incidents.incidents` in platform-db)                                                 |
| `task detector:copy-models`                  | Copy the trained shop models into the detector's test fixtures (behaviour and end-to-end tests, ADR 0044)   |

Platform API (Phase 6, ADR 0047-0049): `services/platform-api`, with its own `api` schema in platform-db, on http://127.0.0.1:8150 (OpenAPI page `/docs`). It logs in as the role `platform_api`, which reads every service's tables and writes only `api`. The dashboard's admin account comes from `API_ADMIN_USERNAME` and `API_ADMIN_PASSWORD` in `.env`, and tokens are signed with `JWT_SECRET` from `.env`; the user sets all three.

| Command                         | What it does                                                                                                                                                     |
| ------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `task up PROFILES=pipeline,api` | platform-db, `api-migrate` (role, schema, tables, admin account), then the API in Docker on http://127.0.0.1:8150                                                |
| `task api:migrate`              | Create or update the API's role and its `api` schema in platform-db, migrate its tables as that role, then the admin account (needs `task up PROFILES=pipeline`) |
| `task api:serve`                | Migrate, then run the API on this machine (needs `JWT_SECRET` in `.env`)                                                                                         |
| `task api:users`                | The dashboard's accounts: role, and whether each has a password (never the hash)                                                                                 |

ML (`logad`, run from the repo root). `task ml:repro` runs the whole pipeline (`ml/dvc.yaml`, settings in `ml/params.yaml`); the single steps below are for debugging. With `task up PROFILES=ml` running, evaluations are logged to MLflow at http://127.0.0.1:5000.

| Command                    | What it does                                                                                    |
| -------------------------- | ----------------------------------------------------------------------------------------------- |
| `task ml:download`         | Download and verify Loghub HDFS_v1 into `ml/data/raw/` (178 MB)                                 |
| `task ml:parse`            | Drain3-parse `HDFS.log` into `ml/data/interim/hdfs_v1/*.parquet`                                |
| `task ml:sessionize`       | Build labelled block sessions + chronological split (`processed/`)                              |
| `task ml:featurize`        | Event-count matrix per session (vocabulary from train only + OOV)                               |
| `task ml:train`            | Fit PCA, Isolation Forest + supervised reference; val AP only                                   |
| `task ml:train-deep`       | Train DeepLog (PyTorch, CPU, ~80 s); scores val/test like `ml:train`                            |
| `task ml:kaggle-bundle`    | Write the LogBERT upload file for Kaggle (no test labels; see runbook)                          |
| `task ml:import-external`  | Check the Kaggle LogBERT zip against local data; log it to MLflow                               |
| `task ml:export`           | Export PCA + DeepLog to ONNX; fails if ONNX Runtime disagrees                                   |
| `task ml:bench`            | Time PyTorch / scikit-learn against ONNX Runtime (`latency.json`)                               |
| `task ml:register`         | Register ONNX models in MLflow; champion = best validation AP                                   |
| `task ml:fetch`            | Download a model by alias (`MODEL_ALIAS=challenger`); show threshold                            |
| `task ml:evaluate`         | Thresholds from val, test once; writes `docs/results/hdfs-benchmark.md`                         |
| `task ml:repro`            | Run the pipeline with DVC; re-runs only stages whose inputs changed                             |
| `task ml:metrics`          | Compare metrics with the last commit (`dvc metrics diff`)                                       |
| `task ml:check-parse`      | Compare templates with Loghub's reference (grouping accuracy)                                   |
| `task ml:export-shop`      | The shop's logs from platform-db as traces + windows, fault-labelled                            |
| `task ml:train-shop`       | The shop's window (PCA, ONNX) and trace (known patterns) models                                 |
| `task ml:register-shop`    | Register both in MLflow: `shop_windows`, `shop_traces` (`champion`)                             |
| `task ml:eda`              | Re-run the EDA notebook (`ml/notebooks/`) and save its outputs                                  |
| `task ml:record-behaviour` | A campaign's real minutes with the live detector's verdicts, for the behaviour tests (ADR 0044) |
| `task ml:test`             | Run the `logad` tests                                                                           |

## Repo layout

| Path                  | Contents                                                                              |
| --------------------- | ------------------------------------------------------------------------------------- |
| `libs/py-common/`     | Shared Python code: settings, logging, Kafka client, models from contracts            |
| `libs/log-templates/` | Log messages to templates (masking + Drain3), for `ml/` and the ingestor (ADR 0025)   |
| `services/`           | `shop-*` (the monitored demo shop) and the platform services                          |
| `dashboard/`          | React app                                                                             |
| `loadtest/`           | k6 scripts in TypeScript (run by k6, not Node): the shop's traffic                    |
| `ml/`                 | `logad` package: parsing, sessionizing, features, models, evaluation, ONNX            |
| `contracts/`          | JSON Schemas, the source of truth for message shapes (ADR 0027); later `openapi.json` |
| `deploy/`             | Configs mounted into Compose containers (and their tests); later Helm, k3d            |
| `docs/`               | Plan, ADRs, results, runbooks                                                         |

## Tooling

- **Python 3.12** via a **uv workspace** (root `pyproject.toml`). Members: `libs/*`, `services/*` (Python ones), `ml`. ruff, mypy (strict) and pytest are configured in the root `pyproject.toml`. Sync with `uv sync --all-packages --all-extras --locked`, as `task setup` does: a plain `uv sync` removes the extras, PyTorch among them. Python services log with `py_common.logs` (structlog). Tests with Testcontainers ask for the `docker` fixture (root `conftest.py`, which also pins the Ryuk image): they need Docker running and are skipped without it (but fail in CI).
- **Node 24.16 or newer** (24.24.0 on the laptop) via **npm workspaces** (root `package.json`); Node 24.15 crashes at random on Windows (ADR 0021). ESLint flat config in `eslint.config.js`, Prettier in `.prettierrc.json`. Version in `.nvmrc`. Node runs TypeScript files directly by dropping the types (no enums, namespaces or parameter properties: `erasableSyntaxOnly`); `tsc` checks types in `task lint` and builds `dist/` for images. Tests use Vitest.
- **Go** via `go.work`; each Go service is its own module. golangci-lint v2 config in `.golangci.yml`.
- **pre-commit** runs ruff, Prettier, gitleaks and basic file checks on every commit.

## Conventions

- Conventional commits: `feat:`, `fix:`, `chore:`, `docs:`, `test:`, `ci:`, `refactor:`.
- Branch names: `feat/...`, `fix/...`, `chore/...`, `ci/...`, `docs/...`.
- Services log JSON to stdout. Every line carries `service` and `level`; lines written while handling a request also carry `request_id`, `trace_id` and `span_id`. The full format (fixed `msg` text, values in fields, level names) is in ADR 0014. Library log lines with values inside the text (httpx, uvicorn, Alembic) are turned down to warnings.
- Traces and metrics (ADR 0017): W3C `traceparent` between services (OpenTelemetry; spans are not exported), and `GET /metrics` with one histogram, `http_server_request_duration_seconds{method, route, status_code}`, the same in every service.
- Fault hooks (ADR 0018): with `FAULT_TOKEN` set in `.env`, each shop service has `GET/PUT/DELETE /admin/faults` (error rate, latency, memory leak) and `POST /admin/crash`, behind `Authorization: Bearer <token>`. Admin requests are not logged, traced or counted (the detector must see only symptoms); faults hit the shop's routes, not the probes or `/metrics`. Empty token: the routes do not exist.
- Shop traffic (ADR 0019): k6 journeys (browse, abandon a cart, buy, mistakes) start at a rate that follows a day squeezed into 60 minutes. k6 sends no `traceparent`: one request is one trace. Settings are `TRAFFIC_*` variables; the container `shop-traffic` is part of the Compose profile `shop`.
- Shop images and Compose (ADR 0020): one small image per service, built from the repo root (`services/*/Dockerfile`, root `.dockerignore`), not running as root; health checks on `/healthz`; memory limits with no swap (`memswap_limit` = `mem_limit`, as in Kubernetes); `restart: unless-stopped`, so a crash or an out-of-memory kill ends in a restart. CI builds the three images.
- Log collection (ADR 0024): the OpenTelemetry Collector reads Docker's log files and keeps only lines whose Compose project label is its own project's (`COMPOSE_PROJECT` from `${COMPOSE_PROJECT_NAME}`: `log-anomaly-platform` for the everyday stack; chaos-controller gets the same), so a new shop service needs `logging: *shop-logs` in Compose. Records in `logs.raw` are OTLP JSON: body = `msg`, severity = `level`, resource `service.name`, the other fields as attributes (JSON numbers become floats). After editing `deploy/otel-collector/config.yaml`, run `docker compose restart otel-collector`.
- log-ingestor (ADR 0026): `logs.raw` → templates (`libs/log-templates`) → platform-db and `logs.parsed`. A line's `event_id` is a hash of its content: Postgres stores it once, and readers of `logs.parsed` (at least once) drop repeats by `event_id`. `log_events` has one partition per UTC day. On any database or Kafka error it exits (crash-only) and Compose restarts it. Retention (ADR 0028): it also drops whole days older than `RETENTION_DAYS` (`LOG_RETENTION_DAYS` in `.env`, default 7), at start and then hourly. Progress markers (ADR 0039): after each batch's lines, every partition of `logs.parsed` gets one (`IngestProgress`, `contracts/logs.parsed.progress.schema.json`, Kafka header `kind: progress`, helpers in `py_common.progress`): the latest line time read so far, never going back. Readers of `logs.parsed` must skip or use them; test helpers see them as `Sent.is_progress`. Its tests (Postgres and Redpanda via Testcontainers) are in `services/log-ingestor/tests/`, helpers in `ingestor_testing.py`; `test_pipeline.py` runs the whole ingestor in a thread through `runner.serve(settings, stop)` (ADR 0029).
- Message contracts (ADR 0027): each topic's message is a JSON Schema in `contracts/<topic>.schema.json` (draft 2020-12), with valid and invalid examples in `contracts/examples/<topic>/`. Never edit the generated code (`py_common.contracts`, `contracts/ts/`): change the schema, then `task contracts:generate`. Every field is required (no value = `null`); readers ignore unknown fields (Python: `Model.model_validate_json(value, strict=True)`), writers send only declared ones (a writer-side test with jsonschema); no integers beyond 2⁵³. Shared test helpers: `contracts_testing.py` in `libs/py-common/tests/`.
- chaos-controller (ADR 0030): one named fault at a time (`scenarios.py`), through Toxiproxy, the shop's fault hooks (always with `duration_s`, so they end by themselves) and the Docker API (kill, then start: a killed container is not restarted by its policy). Docker access is limited to this Compose project's three shop services. Each fault is a row in `chaos.faults` (platform-db): `started_at` once injection worked, `ended_at` once healing worked; these are the ground truth for the evaluation. A fault's length is timed by the wall clock that stamps them (checked every 0.5 s), not by asyncio's clock, which runs about 6 % slow in Docker Desktop's VM. At start it heals everything and marks unfinished rows `aborted`. It has no `logging: *shop-logs`, so the detector never reads its lines. Campaigns (ADR 0031): N faults drawn from a recorded seed in shuffled rounds (each scenario once per round, never twice in a row), a quiet gap before each and after the last; a row in `chaos.campaigns`, faults linked by `campaign_id`. A campaign claims the runner, so nothing else starts until it ends; it stops at the first failed fault and is never resumed after a restart (`aborted`).
- Topics (ADR 0023): made only by `deploy/redpanda/create-topics.sh` (automatic creation is off), which also sets their retention; a new topic or setting goes there and into `deploy/tests/test_redpanda_topics.py`.
- shop-orders' design (order flow, deadlines, database faults) is in ADR 0015. shop-payments' simulation (declines, processing time) is in ADR 0016.
- The shop's dataset (ADR 0032): `logad export` (`ml/src/logad/shop.py`, extra `logad[platform]` for psycopg) reads platform-db and writes `ml/data/processed/shop/<baseline|campaign-N>/`. A line's key is `service | level | template`, plus `method route status` for request lines; traces are keys in time order; windows are every service × minute, a silent service kept, a minute with no lines at all left out. Rows overlapping a fault (its request to `--margin` s after its end) get its `fault_id`; the export labels, it does not filter. The live detector (5.4) must build the same key. Recording the baseline: `docs/runbooks/shop-baseline.md`.
- The shop's window model (ADR 0033): `ml/src/logad/shop_windows.py`. One PCA residual model per service (standard weighting: each feature divided by its training spread), on the features listed in `windows.json` (key counts, unseen lines, counts, request times). Trained on the baseline's first 75 % of minutes; the threshold sits just above the highest held-out normal score (`THRESHOLD_MARGIN`), so held-out normal never alerts. Isolation Forest is trained for comparison only and never exported. The dev set (`ml/data/processed/shop/chaos-checks/`, real faults of 2026-12-16) only measures, it never sets a threshold. The detector (5.4) must build the same rows (`feature_matrix`) and uses `score >= threshold`.
- The shop's trace model (ADR 0034): `ml/src/logad/shop_traces.py`. A trace's pattern is its keys, sorted (the order of lines across services is not reliable); the deployed model is the set of patterns of the baseline's normal training traces (`traces.json`), and a trace alerts when its pattern is not one of them. Traces with an error line never train. LogBERT-lite is trained on the same patterns for comparison only and never exported. The detector (5.4) must build the same keys, wait until a trace is finished, sort its keys and look the pattern up.
- The detector's core (ADR 0035): `services/detector` rebuilds `logad export`'s keys, minute rows and traces from `logs.parsed` lines without importing `logad` (`lines.py`, `windows.py`), loads both models with checks against their manifests (`models.py`), and judges them (`detect.py`). Time is the lines' own: the watermark is the latest line time minus 15 s. Windows are whole UTC minutes, never sliding; every model service is scored, a silent one too, but a minute with no line at all is not. A trace is judged 5 s after its last line. The first window after a start is a warm-up, and so is every trace with a line in it. `tests/test_parity.py` requires `logad`'s verdicts on the same lines (made-up traffic, the real dev set when its DVC outputs exist, the export's SQL), so a change to the key, row or trace rules goes into both. Test helpers are in `detector_testing.py`; the `trained` fixture trains real models with `logad`. `Detector.held()` counts what it keeps in memory; `tests/test_buffers.py` requires it to stay flat over hours of traffic and every line to be counted once. Its verdicts (ADR 0036): each alert (a window at or above its threshold, or an anomalous trace) is one `anomalies` message (`contracts/anomalies.schema.json`, built in `verdicts.py`) whose `anomaly_id` is a hash of what was judged and the model version, so repeats are dropped by ID; every scored window and every anomaly is also a row in platform-db's `detector` schema (`detector migrate`, its own Alembic version table), written once. The service (ADR 0037, `runner.py`): one detector assigns itself every partition of `logs.parsed` (an advisory lock makes a second copy wait); each partition is a source of the core, whose clock is the source furthest behind, each at the later of its latest line and its latest progress marker (`Detector.progress`, ADR 0039), so a silent partition still moves on and one whose lines are on their way holds it back. Per batch: store, send the anomalies not sent yet (`published_at` null: the table is the outbox, also emptied at start), mark them, send a progress marker if judged time entered a new minute, then commit. The marker (ADR 0040, `DetectorProgress`, `contracts/anomalies.progress.schema.json`, header `kind: progress`) carries `Detector.judged_until`: every window ending at or before it is closed and every trace whose last line is at or before it is judged, their anomalies sent before it; readers of `anomalies` must skip or use them. A restart loses the open minute and the warm-up one. `tests/test_service.py` (Redpanda + Postgres) requires the core's verdicts on the same lines; its `Surroundings.send` writes a batch as log-ingestor does, markers included; `Surroundings.sent()` skips the detector's markers and `Surroundings.markers()` checks them. Its models (ADR 0038, `champion.py`): the versions MLflow's alias `champion` points at, through MLflow's REST API (httpx, not the mlflow package), into a cache (`MODEL_CACHE_DIR`; the Compose volume `detector-models`); asked again every 30 s and swapped in between batches. A version failing its checks is refused and the running models stay; at start, with MLflow down or the champion refused, the cache's last versions load. `MODELS_FROM=folders` (`TRACES_DIR`, `WINDOWS_DIR`) is for tests. The real-MLflow tests use the stack's image (`docker compose --profile ml build mlflow`); `FakeMlflow` in `detector_testing.py` covers the failures. Its model events (ADR 0046, `model_events.py`): each load at start, swap, refused version and fallback to the cache is a row in `detector.model_events` (migration 0003). `Champions.take_events()` hands them to the runner, which stores them at start and after each check (a swap only once the core took it); with folders, `loaded` with no version. The tests' `database` fixture empties it too.
- The incident correlator (ADR 0041, `services/correlator`): reads `anomalies` and keeps one incident open at a time, across services; every anomaly that comes while it is open joins it. Its ID is its first anomaly's. It resolves when a progress marker's `judged_until` reaches its latest anomaly's end plus `RESOLVE_AFTER_S` (180 s), so anomalous minutes with fewer than 3 normal minutes between them are one incident, and a detector that is behind or stopped never resolves one. Severity only rises: critical (a service silent, or error lines in two services' alerting minutes), major (error lines), minor. Events `opened`, `escalated`, `resolved` are logged and stored. The core (`correlate.py`) is pure; platform-db's `incidents` schema (`correlator migrate`, its own Alembic version table) has `incidents` (as it is now; a partial unique index allows one open), `incident_anomalies` (every anomaly taken: repeats are dropped by ID) and `incident_events`. Per batch: drop repeats, correlate, store in one transaction, then commit; at start it loads the open incident. The topic must have one partition (checked at start). `START_FROM` defaults to `latest`. Test helpers are in `correlator_testing.py`; `tests/test_service.py` (Redpanda + Postgres) requires the core's incidents from the same topic. Discord (ADR 0042): `incident_events` is also an outbox (`notified_at`, `notification`: sent, expired, rejected); the notifier (`notify.py`) is a chore of the loop that sends the oldest unsent events, at most one message per `NOTIFY_EVERY_S` (5 s) with up to 10 embeds (`discord.py`, within Discord's limits, `allowed_mentions` empty), marks them once Discord confirms (`?wait=true`), follows `X-RateLimit-*` and 429 `retry_after`, backs off 2 s to 5 min when Discord fails, stops until a restart on 401/403/404, marks other 4xx `rejected` and events older than `NOTIFY_MAX_AGE_S` (1 h) `expired`. `DISCORD_WEBHOOK_URL` is the user's secret, in `.env` only (a `SecretStr`, validated as a Discord webhook URL, or `http://127.0.0.1` for fakes): never log it or an httpx error's text (types only); httpx and httpcore are turned down to warnings. Unset: incidents are only logged. `FakeDiscord` in `correlator_testing.py` is a webhook on this machine for tests.
- The chaos evaluation (ADR 0043): `logad chaos-eval` (`ml/src/logad/chaos_eval.py`, `task chaos:eval`) reads one ended campaign from platform-db: its faults, the incidents with the anomalies they took, and the detector's scored minutes. A fault's span runs from its injection to `--margin` (120 s) after it was healed; an anomaly an incident took whose lines' time meets the span is a signal of it (a window's end excluded). A fault is detected when any incident took a signal of it, one already open included; its time-to-detect is the first signal's `joined_at` (the correlator's clock) minus the fault's `started_at` (chaos-controller's), so both must run in Compose, on one clock. An incident whose lines start in the campaign and that took no signal is a false alarm, counted per hour of the scored minutes that meet no span. Recall and precision get Wilson 95 % intervals. It writes `docs/results/chaos-eval.md` (never edited by hand) and `ml/reports/chaos/campaign-<id>.json`. Running a campaign (24 faults: each scenario 4 times, about 4 h): `docs/runbooks/chaos-eval.md`. Its tests make incidents with the correlator's own core and Store (`correlator_testing.py` is on mypy's path).
- Model-behaviour tests (ADR 0044): `services/detector/tests/fixtures/deployed/` is a copy of the deployed models (`task detector:copy-models` after retraining; a test fails while it differs from `ml/data/models/`), and `fixtures/recorded/campaign-<id>/` holds real minutes recorded by `logad record-behaviour` (`task ml:record-behaviour`, `ml/src/logad/behaviour.py`), chosen by rule, each with the live detector's verdicts. `test_behaviour.py` replays them through the core: normal minutes raise nothing, a fault's minute raises what the live detector raised, and the known false alarm is a strict xfail (a model that fixes it is noticed). The fixtures are byte-exact, so Prettier skips them.
- platform-api (ADR 0047, `services/platform-api`): its tables live in platform-db's `api` schema, with its own Alembic version table (`api.users`, revision 0001). It logs in as the role in `DATABASE_URL` (`platform_api`), never as platform-db's owner (`migrate` compares it with `ADMIN_DATABASE_URL`; `serve` asks Postgres at start and exits 2 for a superuser or the database's owner): `LOGIN` and no other right, a member of `pg_read_all_data` (every table, later ones too), and the owner of `api` only, so it changes nothing outside `api`. `platform-api migrate` connects as the owner (`ADMIN_DATABASE_URL`), creates or updates the role (its password from `DATABASE_URL`, set on every run) and the schema, then applies the migrations as the role. `tests/test_access.py` is the permission matrix: a table another service adds goes into its `OTHERS`. Its tests run every service's migrations in one Postgres; helpers are in `api_testing.py`. Accounts (ADR 0048, `users.py`, `passwords.py`): argon2id hashes (pwdlib's defaults, RFC 9106: 64 MiB, 3 passes, 4 lanes), replaced at the next sign-in when weaker; a wrong password, an unknown user and the demo account each cost one argon2 check, so failures look and take the same. `migrate` then creates or updates the admin from `API_ADMIN_USERNAME`/`API_ADMIN_PASSWORD` (at least 12 characters; empty: none, with a warning); a matching password keeps its hash. The demo account `demo` (migration 0002) is a viewer with no password and never signs in with one; only a viewer may have none. Settings use `hide_input_in_errors` and the CLI logs errors without their input, so no password reaches a log line; tests check both. Sign-in (ADR 0049, `tokens.py`, `sessions.py`, `auth.py`): HS256 JWTs with `JWT_SECRET` (at least 32 characters; `serve` exits 2 without it), read with HS256 only and every claim required; the access token (15 min, `aud=platform-api:access`, role inside, no database read) goes in the body and `Authorization: Bearer`; the refresh token (7 days, `aud=platform-api:refresh`, only `jti` and `sub`) only in the cookie `refresh_token` (HttpOnly, Secure, SameSite=Strict, Path=/auth). `api.refresh_tokens` (migration 0003) keeps each refresh token's ID, never the token: a refresh replaces it in its family; a replaced one coming back after 10 s revokes the family, within 10 s it is "refreshed by another tab: try again"; logout revokes the family, a new admin password all the admin's. Routes needing a user take `Depends(signed_in)` (401) or `Depends(admin_only)` (403). At most 2 argon2 checks run at once (`passwords.AT_ONCE`: 64 MiB each). HTTP tests use `client` (conftest: HTTPS TestClient, the admin made, `/probe/admin` an admin-only route).
- The end-to-end test (ADR 0045): `deploy/tests/test_e2e.py`, marked `e2e`, which pytest's `addopts` leave out (`task test:e2e` and CI's `e2e` job run it). It runs the stack as the Compose project `log-anomaly-e2e` (`deploy/e2e/compose.yml`: no fixed ports, platform-db on a free port Docker picks, the detector on the deployed-models copy without MLflow) with `deploy/e2e/e2e.env` instead of `.env`, after taking every variable the Compose files read out of its environment (task puts `.env`'s there): never the user's Discord webhook or fault token (a new random token each run), checked before start without showing a value. It waits for 3 scored minutes with no incident open (the start opens one), injects `db_outage` from inside chaos-controller's container, and requires an incident whose first anomaly meets the fault, with shop-orders' errors in it. It removes only its own project (`down --volumes`), before and after. A new published port in `docker-compose.yml` needs a `ports: !reset []` in the override (the quick check, which `task test` runs, fails without it).
- At the end of a phase, tick its checkboxes in `docs/PLAN.md`.
