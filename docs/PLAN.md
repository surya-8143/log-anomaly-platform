# Log Anomaly Detection Platform (AIOps): Implementation Plan

## Context

**Why:** a single portfolio project for the user's resume that shows real depth in frontend, backend, testing, DevOps, CI/CD, and **a machine-learning model they trained and evaluated themselves** (not just a call to an AI API).

**What it is:** a mini "Datadog with ML". A small demo shop app runs and writes logs. A pipeline collects and parses the logs. Trained models detect anomalies in real time. A React dashboard and Discord alerts show the incidents. A fault injector deliberately breaks the shop to prove the detection works. Everything is deployed for free with GitOps.

**User's constraints (must be respected throughout):**

- **$0 budget:** only free tiers and open-source tools. No paid APIs or services.
- **No deadline:** go for depth and quality over speed.
- **GPU training:** Kaggle Notebooks first (free weekly GPU quota, runs with the laptop closed). Google Colab for quick experiments. The same notebook works on both.
- **Built with Claude Code in VS Code.** The user must be able to **explain every part in interviews**, so Claude teaches while it builds (see Ground rules).
- **Machine:** Windows 11, i5-1235U (12 threads), **16 GB RAM**, Intel Iris Xe (**no CUDA GPU**), 209 GB free on D:.
  - Already installed: git, Python 3.11, Node 20 + npm, Docker, kubectl, gh, Go, WSL.
  - Still missing: **uv, Task (go-task), helm, k3d, terraform, k6**.
- `D:\Software Engineering` is currently empty. The project folder will be `D:\Software Engineering\log-anomaly-platform` (rename it freely).

## How to use this plan with Claude in VS Code

1. Open `D:\Software Engineering` in VS Code. This plan is saved there as `PLAN.md`.
2. First prompt: _"Read PLAN.md and do Phase 0."_ Phase 0 moves this plan into the repo as `docs/PLAN.md` and creates `CLAUDE.md`, which Claude reads automatically in every new chat.
3. After that, use **one chat per task (or per phase)**: _"Read docs/PLAN.md. We're on Phase 3, task 3.2. Explain the approach first, then build it."_
4. At the end of each phase: tick the checkboxes in `docs/PLAN.md`, open a PR, wait for CI to pass, merge, then do the explain-back and your-turn items.

## Ground rules (Phase 0 copies these into CLAUDE.md)

- **Teach mode:**
  - Before each task, explain what will be built and why, in plain words.
  - After it, summarize what was built, how to run it, and what to look at.
  - Significant choices get an ADR (Architecture Decision Record) in `docs/adr/`.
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
  - Cap Docker Desktop at 8 GB in `%UserProfile%\.wslconfig`.
  - The default local stack should stay under about 6 GB; heavier parts go behind Compose profiles.
- **Python dependencies:** torch is only in `ml[train]`. Services use **onnxruntime** only, which keeps their images small.

## Architecture

```
k6 traffic ─► storefront (Node/TS) ─► orders (Python) ─► payments (Go)
                                          │ via Toxiproxy
                                          ▼
                                       Postgres
   each service writes JSON logs to stdout (with trace_id) and exposes /metrics
            │
   OpenTelemetry Collector ─► Redpanda topic: logs.raw
            │
   log-ingestor (Drain3 parsing) ─► Postgres (logs, templates)
            │                     └─► topic: logs.parsed
            ▼
   detector (ONNX models: sequence + window) ─► anomalies ─► incidents
            │                                   └─► topic: events.live, Discord webhook
            ▼
   platform-api (FastAPI: REST + WebSocket) ◄── dashboard (React)

   chaos-controller ─► faults (Toxiproxy, stopping containers/pods, error flags)
                       + records ground-truth fault windows

   MLflow (experiment tracking + model registry) ◄── ml/ training
                       (laptop CPU, Kaggle GPU, retraining CronJob)

   Prometheus + Grafana monitor everything
```

### Tech stack

| Area          | Choice                                                                                                                                                 |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Python        | 3.12 via **uv** (workspace), FastAPI, SQLAlchemy 2 + Alembic, structlog, pydantic v2, ruff, mypy, pytest                                               |
| Node          | Fastify + pino (storefront), Vite + React + TypeScript (dashboard), npm workspaces, ESLint, Prettier, Vitest                                           |
| Go            | net/http + log/slog (payments), golangci-lint                                                                                                          |
| Streaming     | Redpanda (Kafka-compatible, single node in dev mode), confluent-kafka / aiokafka                                                                       |
| Database      | PostgreSQL 16 (logs table partitioned by day)                                                                                                          |
| Log parsing   | **Drain3** (online Drain algorithm) with a masking config shared between `ml/` and the ingestor                                                        |
| ML            | scikit-learn (PCA, Isolation Forest), PyTorch (DeepLog LSTM, LogBERT-lite), **ONNX Runtime** for serving, MLflow, DVC, pandera                         |
| Frontend      | Tailwind, shadcn/ui, TanStack Query + Virtual, React Router, ECharts, API client generated from OpenAPI (openapi-typescript)                           |
| Testing       | pytest + Testcontainers + Hypothesis, Vitest + React Testing Library + MSW, go test, Playwright, k6, JSON Schema contract tests                        |
| DevOps        | Docker (multi-stage, non-root, amd64 + arm64), Compose profiles, k3d / k3s, Helm, Terraform (OCI), Argo CD, Sealed Secrets, Traefik with Let's Encrypt |
| Observability | OpenTelemetry Collector, Prometheus, Grafana (dashboards and alerts stored as code)                                                                    |
| CI/CD         | GitHub Actions, GHCR, cosign keyless signing + SBOM, CodeQL, Trivy, gitleaks, Dependabot, release-please                                               |

### Repo layout

```
log-anomaly-platform/
  CLAUDE.md  README.md  Taskfile.yml  docker-compose.yml  pyproject.toml (uv workspace)  package.json (npm workspaces)
  .github/workflows/   contracts/ (JSON Schemas + openapi.json)   observability/ (otel, prometheus rules, grafana json)
  libs/py-common/      shared settings, logging, Kafka client, pydantic models generated from contracts/
  services/  shop-storefront/ (Node)  shop-orders/ (Py)  shop-payments/ (Go)
             chaos-controller/ (Py)  log-ingestor/ (Py)  detector/ (Py)  platform-api/ (Py)
  dashboard/           React app (nginx image in prod)
  ml/                  src/logad/ (parsing, sessionize, features, models/, evaluate, export_onnx, registry)
                       notebooks/  dvc.yaml  params.yaml  tests/
  e2e/  loadtest/      Playwright, k6
  deploy/  helm/ (one chart per service + umbrella)  k3d/  argocd/  terraform/oci/
  docs/  PLAN.md  architecture.md  adr/  results/  runbooks/  testing.md  interview-prep.md
```

### Detection design (the ML core)

**Offline benchmark (Loghub HDFS):**

- A _session_ is one BlockId. Labels come from `anomaly_label.csv`.
- Data is split chronologically into train / validation / test.
- Unsupervised models train on **normal sessions only**. Thresholds are picked on validation and reported on test.
- Metrics: precision, recall, F1. Compare against published numbers and cite the source.

**Live system, two models:**

1. **Sequence model, per trace.** The template sequence of one request (`trace_id`) across all services goes through DeepLog or LogBERT-lite. Catches abnormal request flows.
2. **Window model, per service.** Inputs: template counts, error ratio and log volume over 30 s windows with a 10 s step, scored by Isolation Forest. Windows are emitted even when empty, so a service that dies and goes **silent** is detected too.

- Extra signal: the rate of never-seen-before templates.

**Incidents:**

- Anomalies within 60 s of each other are grouped into one incident (severity, affected services, top templates, sample logs).
- An incident auto-resolves after 3 normal windows.
- Discord alert on open and on resolve, rate-limited.

**Ground truth:** chaos-controller records every injected fault (type, target, start, end). These labels are used to evaluate and retrain the live models. Windows that overlap a fault are never used as "normal" training data.

**Own-system metrics:**

- Incident recall and precision
- False alarms per hour of normal traffic
- Median and p90 **time-to-detect** (target: median ≤ 60 s)

## Phases

### Phase 0: Setup

- [x] 0.1 Install tools: uv, Task, helm, k3d, terraform, k6 (winget where available). Write `.wslconfig` with a memory cap of 8 GB. The **user** runs `gh auth login`.
- [x] 0.2 Create the repo and its starter files:
  - Create `log-anomaly-platform/` and run `git init` (branch `main`).
  - Add `.gitignore`, `.gitattributes` (LF), `.editorconfig`, MIT LICENSE, a README stub.
  - Create `CLAUDE.md` with the ground rules above.
  - Move this plan to `docs/PLAN.md`.
  - Add `docs/adr/0001-record-architecture-decisions.md`.
- [x] 0.3 Monorepo tooling:
  - uv workspace (`libs/*`, `services/*`, `ml`), npm workspaces, Go module.
  - Config for ruff, mypy, pytest, ESLint, Prettier and golangci-lint.
  - pre-commit hooks (ruff, prettier, gitleaks).
  - `Taskfile.yml` with `setup`, `lint`, `test`, `up`, `down`.
- [x] 0.4 GitHub setup:
  - Create a **public** repo with `gh` (public repos get unlimited free Actions minutes).
  - Add a first `ci.yml` that only runs lint.
  - Add Dependabot and branch protection.
- **Done when:** `task lint` passes locally and on a PR in GitHub Actions.

### Phase 1: ML baseline on Loghub HDFS (laptop CPU)

- [x] 1.1 Create the `ml/` package `logad`. Add a downloader for Loghub HDFS_v1 (Zenodo). **Ask the user first and state the size.** Data goes to `ml/data/raw/` (gitignored); verify a checksum.
- [x] 1.2 Parsing:
  - Drain3 with masking (block IDs, IPs, numbers) produces parquet files (timestamp, template_id, template).
  - Sanity-check the template count against Loghub's reference parsed file.
- [x] 1.3 Group lines into sessions by BlockId, producing template-ID sequences with labels. Make a chronological train/validation/test split.
- [x] 1.4 Features: event-count matrix, with optional TF-IDF weighting.
- [x] 1.5 Models:
  - PCA (residual-error threshold) and Isolation Forest.
  - Supervised logistic regression **as a reference upper bound only**, clearly labeled as not used in production.
- [x] 1.6 Evaluation module: precision/recall/F1, confusion matrix, PR curve. Thresholds are chosen on validation only.
- [x] 1.7 Tracking and reproducibility:
  - MLflow server in Compose (`ml` profile, Postgres backend).
  - DVC pipeline `dvc.yaml`: download → parse → sessionize → featurize → train → evaluate, driven by `params.yaml`.
- [x] 1.8 Tests:
  - Unit tests for masking, parsing and sessionizing.
  - Hypothesis property tests for the parser.
  - pandera schemas for the parquet outputs.
  - A tiny fixture dataset (~200 lines) committed to the repo, for CI.
- [x] 1.9 EDA notebook `ml/notebooks/01-hdfs-eda.ipynb`: template frequency, session lengths, anomaly ratio.
- **Done when:**
  - `dvc repro` writes `docs/results/hdfs-benchmark.md`.
  - The runs are visible in the MLflow UI.
  - `task ml:test` passes in CI.
- **Explain-back:** What is a log template? Why train only on normal data? Why tune the threshold on validation and not on test?
- **Your turn:** add a session-length feature and report how F1 changes.

### Phase 2: Deep models: DeepLog (CPU) + LogBERT-lite (Kaggle GPU)

- [x] 2.1 DeepLog in PyTorch:
  - An LSTM predicts the next template from a window of 10.
  - A line is an anomaly if the real next template is not in the top-g predictions.
  - Train on normal sessions on the CPU; tune g on validation.
- [x] 2.2 Export to ONNX:
  - A parity test checks that PyTorch and ONNX Runtime outputs match within tolerance.
  - A latency benchmark measures inference time.
- [x] 2.3 MLflow model registry: register the models, use the aliases `champion` and `challenger`, and add a model card in `docs/`.
- [x] 2.4 LogBERT-lite: a small transformer trained with masked template prediction; the anomaly score is how many masked tokens it gets wrong. Notebook `ml/notebooks/kaggle_logbert.ipynb`:
  - Installs `logad` from the public GitHub repo (with uv, since task 2.7).
  - Reads the parsed sequences, which the user uploads as a **private Kaggle Dataset**.
  - Trains on the GPU.
  - Writes the ONNX model and `metrics.json` to the output.
  - A path-switch cell makes it run on Colab too.
- [x] 2.5 `task ml:import-external` logs the downloaded Kaggle output into local MLflow.
- [x] 2.6 Extend the benchmark table with training time, inference latency and model size.
- [x] 2.7 After the Kaggle run: an `import_logbert` DVC stage with the zip as its input, LogBERT in the evaluation (its one test measurement), the latency benchmark, the registry and the model card.
- **User steps:**
  - Create a Kaggle account and verify a phone number (unlocks the GPU).
  - Upload the dataset.
  - Run the notebook with "Save & Run All".
  - Download the output.
- **Done when:** 4–5 models are compared in the benchmark doc, and the best one is in ONNX and registered as `champion`.
- **Explain-back:** How does DeepLog decide something is anomalous? Why ONNX for serving?

### Phase 3: Demo shop (the system being monitored)

- [x] 3.1 `shop-storefront` (Fastify + pino JSON logs): `/products`, `/cart`, `/checkout`; checkout calls orders.
- [x] 3.2 `shop-orders` (FastAPI, SQLAlchemy, Alembic, structlog): creates orders and calls payments. Reaches Postgres **through Toxiproxy**.
- [x] 3.3 `shop-payments` (Go, slog JSON): simulated authorize/capture, fake data only.
- [x] 3.4 OpenTelemetry in all 3 services:
  - Trace context is passed along between services.
  - **Every log line includes trace_id, span_id, service and level.**
  - Each service exposes Prometheus RED metrics (rate, errors, duration) at `/metrics`.
- [x] 3.5 Fault hooks in each service: an internal admin endpoint, protected by a token, that can set an error rate, add latency, leak memory or crash the service.
- [x] 3.6 Traffic generator: a k6 container running realistic user journeys, with traffic that varies over time.
- [x] 3.7 Compose `shop` profile: healthchecks, memory limits, Postgres and Toxiproxy.
- [x] 3.8 Tests:
  - storefront: Vitest + supertest
  - orders: pytest + Testcontainers Postgres
  - payments: Go table tests
- **Done when:** after `task up`, traffic flows and the JSON logs carry trace_ids that match across all 3 services.
- **Explain-back:** How does one checkout's trace_id end up in all three services' logs? Why does orders reach Postgres through Toxiproxy? Why is there no coverage target for the shop's tests?
- **Your turn:** make shop-payments decline currencies the shop does not take (402 `currency_not_supported`, accepted currencies from a setting), test first with a new row in a Go table test.

### Phase 4: Log pipeline

- [x] 4.1 Redpanda (dev mode, 1 GB memory) plus Redpanda Console, in the Compose `pipeline` profile. An init job creates the topics `logs.raw`, `logs.parsed`, `anomalies` and `events.live` with retention.
- [x] 4.2 OpenTelemetry Collector (contrib build):
  - The filelog receiver reads Docker's container log files in Compose, and `/var/log/pods` in Kubernetes (same pipeline config).
  - It parses JSON, batches, and sends to `logs.raw` with the Kafka exporter.
- [x] 4.3 `log-ingestor` (ADR 0026):
  - Consumes `logs.raw` and normalizes records to the contract.
  - Parses with Drain3 online, **reusing the HDFS parser** (moved from `logad.parsing` to `libs/log-templates`, ADR 0025); parser state is persisted.
  - Batch-inserts into Postgres (idempotent via an event-ID hash) and produces to `logs.parsed`.
  - Metrics: logs/sec, parse latency, consumer lag, new templates.
- [x] 4.4 `contracts/*.schema.json` is the source of truth (ADR 0027). Pydantic and TypeScript types are generated from it, with contract tests on both the producer and consumer side.
- [x] 4.5 Retention (ADR 0028): the ingestor drops day partitions older than `RETENTION_DAYS` (default 7) once an hour, to keep disk use small.
- [x] 4.6 Tests: unit (normalizer, idempotency) and integration (Testcontainers Redpanda + Postgres, ADR 0029).
- **Done when:** shop logs show up parsed in Postgres within ~2 s, and consumer lag stays near 0 under k6 load.
- **Explain-back:** Why does the ingestor mark a batch as read only after Postgres stored it and `logs.parsed` confirmed it, and what happens after a crash in between? How can a line be read twice but stored once? Why is `log_events` split into one partition per day?
- **Your turn:** add `ingested_at` (when the ingestor read the line, RFC 3339 in UTC) to the `logs.parsed` contract, following ADR 0027's "Changing a contract": the schema with a valid and an invalid example first, `task contracts:generate`, then the ingestor, test first.

### Phase 5: Real-time detection, chaos, alerts

- [x] 5.1 `chaos-controller` (FastAPI):
  - Scenarios: `db_outage`, `db_latency`, `payments_crash`, `error_spike`, `memory_leak`, `slow_payments`.
  - It acts through Toxiproxy, the fault hooks, and a backend interface: the Docker API in Compose, the Kubernetes API in Kubernetes.
  - Every fault's **ground-truth window** is recorded in Postgres.
  - Campaign mode runs N random faults with gaps between them.
- [x] 5.2 Normal baseline: run traffic for 12–24 h with no faults. A `logad export` command builds the own-system dataset (per-trace sequences and per-service windows). Recorded: [docs/results/shop-baseline.md](results/shop-baseline.md).
- [x] 5.3 Train the live models and register them in MLflow:
  - (a) The trace model: known patterns of normal traces (a trace's keys, sorted), compared with LogBERT-lite ([ADR 0034](adr/0034-shop-trace-model.md), [results](results/shop-traces.md)).
  - (b) The window model: PCA residual per service, deployed as ONNX, compared with Isolation Forest on the same minutes ([ADR 0033](adr/0033-shop-window-model.md), [results](results/shop-windows.md)).
- [x] 5.4 `detector` service:
  - (a) The core ([ADR 0035](adr/0035-detector-core.md)): a buffer per trace (judged once no line of it has come for 5 s) and a window per service and whole minute (scored even when the service is silent), in the lines' own time. Runs inference with ONNX Runtime. Whole minutes replace the sliding window first planned: windows starting past the minute gave about 3 false alarms an hour on normal data. Parity tests require `logad`'s verdicts on the same lines.
  - (b) The service ([ADR 0036](adr/0036-anomalies-and-detector-tables.md), [ADR 0037](adr/0037-detector-service.md)): consumes every partition of `logs.parsed`, its clock following the one furthest behind, and writes each anomaly to the `anomalies` topic and to platform-db's `detector` schema with every scored minute (an outbox, so a crash loses none). Compose profile `detector`.
  - (c) Loads `champion` at startup and polls the registry, **hot-reloading** when the alias changes ([ADR 0038](adr/0038-detector-models-from-the-registry.md)): MLflow's REST API every 30 s, a new version swapped in between batches, a version failing its checks refused, and a cache for starts while MLflow is down.
- [x] 5.5 Incident correlator: opens, updates and resolves incidents. Discord webhook alerts, rate-limited; the **user** creates the webhook and stores it as a secret.
  - (a) The detector's progress markers on `anomalies` ([ADR 0040](adr/0040-progress-markers-on-anomalies.md)): how far its verdicts are, so incidents resolve in the lines' own time.
  - (b) `services/correlator` ([ADR 0041](adr/0041-incident-correlator.md)): one incident at a time across services, every anomaly while it is open joins it; it resolves once 3 minutes past its last anomaly are judged; severity only rises. The plan's "within 60 s of each other" became "fewer than 3 normal minutes between them".
  - (c) Discord ([ADR 0042](adr/0042-discord-notifier.md)): the events table is an outbox; at most one message every 5 s with up to 10 events; Discord's rate limits followed; back-off when it fails; stops on a refused webhook. The URL is the user's, in `.env`, and never logged.
- [x] 5.6 Evaluation: a chaos campaign (~20 faults over ~4 h) writes `docs/results/chaos-eval.md` with recall, precision, false alarms per hour, median and p90 time-to-detect, and a breakdown per scenario.
  - (a) `logad chaos-eval` ([ADR 0043](adr/0043-chaos-evaluation.md)): a fault is caught when an incident took an anomaly whose lines' time meets the fault (from its injection to 2 min after it was healed); time-to-detect runs to that anomaly's arrival in an incident; false alarms are counted per hour of the minutes the detector scored outside faults.
  - (b) The campaign ([runbook](runbooks/chaos-eval.md)): 24 faults, so each of the 6 scenarios runs 4 times, over about 4 h, with everything in Compose. Campaign 4 ([results](results/chaos-eval.md)): 23 of 24 faults caught, median time-to-detect 35 s (p90 90 s), 1 false-alarm incident in 1.7 h of normal traffic; the one miss was an error spike during the quietest traffic (3 requests, all lucky). Every alert outside the faults is counted too: the storefront's window model alerted in 17 of 104 normal minutes, the other models in none.
- [x] 5.7 Tests:
  - Unit tests for windowing and buffering. Most came with 5.4; `services/detector/tests/test_buffers.py` adds what the detector holds: after hours of traffic it keeps as much in memory as after one (`Detector.held()`), every line is counted once (in a scored window, the warm-up, late or a repeat), and the edges: a trace judged exactly 5 s after its last line, one across a minute boundary, a line too late for its minute that still joins its open trace.
  - Model-behavior tests: a known bad sequence is flagged, a known normal one isn't. [ADR 0044](adr/0044-model-behaviour-tests.md): a committed copy of the deployed models (`task detector:copy-models`) replays real minutes of campaign 4 (`task ml:record-behaviour`): normal minutes raise nothing, each scenario's minute raises what the live detector raised, and the known false alarm is a strict expected failure.
  - Integration: injecting a fault in the Compose test environment creates an incident row. [ADR 0045](adr/0045-end-to-end-test.md): `task test:e2e` and CI's `e2e` job run the whole stack as its own Compose project (`log-anomaly-e2e`: no fixed ports, its own volumes, none of `.env`'s settings), wait until the stack's own start has settled, inject `db_outage`, and require an incident opened by the fault's anomalies, with shop-orders' errors in it. `task test` leaves it out.
- **Done when:** `task chaos -- db_outage` opens an incident and a Discord message arrives, and the eval report exists.
- **Explain-back:** Why does the detector close a minute by the lines' own time (the watermark, 15 s behind the latest line, and log-ingestor's progress markers) and not by the wall clock, and what went wrong before the progress markers existed? Why does an incident resolve when the detector's `judged_until` passes its last anomaly by 3 minutes, and not 3 minutes after it by the clock? In campaign 4 the storefront's window model alerted in 17 of 104 normal minutes, yet there was only 1 false-alarm incident: how can both be true, and why does the report give both numbers?
- **Your turn:** add time-to-resolve to `logad chaos-eval` (`ml/src/logad/chaos_eval.py`): for each detected fault, the time from its healing (`ended_at`) to the `resolved_at` of the incident that took its first signal; a fault whose incident is still open has none and is counted as unresolved. Show the median per scenario in the report's table. Test first in `ml/tests/test_chaos_eval.py` (an incident resolved 4 minutes after the healing gives 240 s; one still open gives none), then run `task chaos:eval` on campaign 4.

### Phase 6: Platform API (FastAPI)

- [x] 6.1 Alembic schema: users, services, logs (partitioned), templates, anomalies, incidents, incident_anomalies, chaos_runs, model_events.
  - Most of these exist already, each in the schema of the service that writes it: logs and templates (log-ingestor), anomalies (the detector), incidents and incident_anomalies (the correlator), chaos runs (chaos-controller). On 2026-12-22 the user chose that the API gets its own `api` schema and reads the others through a read-only role, and that the detector writes the model events.
  - (a) `detector.model_events` ([ADR 0046](adr/0046-model-events.md)): each load at start, swap, refused version and fallback to the cache, written by the detector, the only one that knows what ran (`task detector:model-events`).
  - (b) `services/platform-api` ([ADR 0047](adr/0047-platform-api-schema-and-role.md)): its `api` schema (users) with its own Alembic history, and its Postgres role `platform_api`, which reads every other schema and writes none of them (`task api:migrate`). The services are the ones the detector scores, so they need no table of their own.
- [x] 6.2 Auth:
  - JWT access and refresh tokens; argon2 password hashing (pwdlib).
  - Roles: viewer and admin. The admin user is seeded from env.
  - A read-only **demo viewer** account for recruiters.
  - On 2026-12-22 the user chose: the access token (15 min) stays in the dashboard's memory and goes in `Authorization: Bearer`; the refresh token is an httpOnly, SameSite=Strict cookie, replaced at each use and recorded in `api.refresh_tokens`, so logout revokes it and a reused one revokes its whole sign-in. Recruiters get in with a "Try the demo" button (`POST /auth/demo`), with no password to publish.
  - (a) Accounts and passwords ([ADR 0048](adr/0048-accounts-and-passwords.md)): argon2id hashes (pwdlib), sign-in that takes as long for an unknown user, the admin account from `.env` (`API_ADMIN_PASSWORD`, set by the user), the demo account with no password (`task api:users`).
  - (b) Tokens and sign-in over HTTP ([ADR 0049](adr/0049-tokens-and-sign-in.md)): the FastAPI app, JWT access and refresh tokens (HS256, `JWT_SECRET` from the user), the cookie, rotation and reuse detection in `api.refresh_tokens`, `/auth/login`, `/auth/demo`, `/auth/refresh`, `/auth/logout`, `/auth/me`, the `signed_in` and `admin_only` checks for routes, `platform-api serve` (`task api:serve`).
  - (c) The API's image and Compose service: profile `api` (`task up PROFILES=pipeline,api`), `api-migrate` then `platform-api` on 127.0.0.1:8150. CI builds the image, starts it, and signs in as the demo viewer.
- [x] 6.3 REST endpoints:
  - Health summary
  - Log search: filters, keyset pagination, Postgres full-text search
  - Templates
  - Anomalies
  - Incidents, including the timeline and sample logs
  - Models: versions, metrics and the current champion, read from MLflow
  - Chaos: listing and running scenarios. Admin only; for demo users, globally rate-limited to 1 run per 10 min.
  - On 2026-12-22 the user chose: log search uses a full-text index that log-ingestor adds; any signed-in user may list scenarios and faults; the admin may start any fault at any time, and demo viewers may start one too, at most 1 run per 10 minutes for all demo users together.
  - (a) log-ingestor's full-text index on `log_events.message` ([ADR 0050](adr/0050-log-search-index.md)).
  - (b) Reading platform-db ([ADR 0051](adr/0051-reading-platform-db.md)), for any signed-in user: `GET /health` (each service's newest scored minute, the newest log line, the open incident), `GET /scores` (scores over time, at most 360 bins per service), `GET /templates` (each with its lines in a span), `GET /anomalies`, `GET /incidents` and `GET /incidents/{id}` (timeline, anomalies, top templates, sample and error lines). Keyset pagination; the API describes the tables it reads itself (`sources.py`), checked against their services' own.
  - (c) Log search ([ADR 0052](adr/0052-log-search.md)): `GET /logs`, full text in the message (`q`, read by `websearch_to_tsquery` with the index's own expression), filters by service, severities, trace, template and span, the newest or the oldest first, keyset pages that skip the days they cannot reach.
  - (d) Models from MLflow ([ADR 0053](adr/0053-models-from-mlflow.md)): `GET /models`, every registered model with its aliases, champion and versions (their evaluation tags as `metrics`), and `running`, what the detector last put to work by its own events; `GET /model-events`. MLflow is asked through its REST API (httpx); without it `/models` is a 503 and every other route works.
  - (e) Chaos through chaos-controller ([ADR 0054](adr/0054-chaos-through-the-api.md)): `GET /chaos/scenarios` (the controller's, with when this user may start one) and `GET /chaos/faults` (from `chaos.faults`, with who started each) for anyone signed in; `POST /chaos/faults`, by the admin at any time and for any length up to an hour, and by demo viewers at a scenario's own length, all of them together at most once in 10 minutes (429 with Retry-After, counted in `api.chaos_starts` under a lock); `POST /chaos/faults/{id}/stop` for the admin. The controller's refusals are passed on; without it `/chaos` is a 503 and every other route works.
- [x] 6.4 WebSocket `/ws/live`: forwards `events.live` to connected dashboards.
  - On 2026-12-22 the user chose: the correlator writes its incident events to `events.live`; the API's WebSocket also reads `logs.parsed` and `anomalies` directly (no copies in Kafka), with one Kafka reader per API process that sends each dashboard the channels and filters it asked for.
  - (a) The correlator writes `events.live` ([ADR 0055](adr/0055-incident-events-on-events-live.md)): each incident event with the incident as it is now (contract `events.live.schema.json`, `IncidentEvent`), from an outbox (`incident_events.published_at`), marked once the topic has confirmed it, at least once and in order.
  - (b) `/ws/live` in the API ([ADR 0056](adr/0056-live-websocket.md)): one Kafka reader per process (`feed.py`) from the newest message of `logs.parsed`, `anomalies` and `events.live`, each message read by its contract; sign-in with the first message (the access token), then `subscribe` to channels (logs by service, severity or trace; anomalies by service or kind, with how far the detector has judged; incidents). The socket closes when the token expires unless a newer one comes first; a dashboard that falls behind drops frames and is told how many (`missed`); at most 100 dashboards per process. WebSockets through uvicorn with wsproto.
- [x] 6.5 OpenAPI exported to `contracts/openapi.json`. Also add rate limiting, CORS, structured errors, `/healthz`, `/readyz` and `/metrics`.
  - On 2026-12-22 the user chose: errors as RFC 9457 problem details; rate limiting built into the API (in memory, per IP on `/auth`, per user elsewhere), with no library.
  - (a) Errors as problem details ([ADR 0057](adr/0057-errors-as-problem-details.md)): every error is `application/problem+json` (`type`, `title`, `status`, `detail`), a 422 lists each field's problem in `errors` without the value sent, a failure is a 500 that hides its cause, and the OpenAPI document says so for every route.
  - (b) Rate limiting and CORS ([ADR 0058](adr/0058-rate-limits-and-cors.md)): a sliding-window count in memory (three numbers per key), `/auth` per client address (10 a minute), the rest per user or per address (300 a minute), answered 429 with Retry-After; probes, CORS preflights and the WebSocket not counted. CORS only for the origins in `CORS_ORIGINS` (none by default, never `*`), with credentials, outside the limits so a 429 carries it.
  - (c) Readiness and metrics ([ADR 0059](adr/0059-readiness-and-metrics.md)): `/readyz` is ready when platform-db answers and the API's own migrations are applied (else a 503 saying why), and lists the other services' missing tables and the live feed's state without requiring them; Compose's healthcheck asks it. `/metrics` on its own port, `METRICS_PORT` (8151), never the public one: ADR 0017's request histogram by route template (empty when no route answered), the rate limits' refusals, and the live feed's dashboards, messages and missed frames.
  - (d) The OpenAPI document kept in `contracts/openapi.json` ([ADR 0060](adr/0060-openapi-contract.md)): `platform-api openapi` (`task api:openapi`) writes it from the code, with the settings' defaults only, never the environment's; `task lint:contracts` (CI's lint) fails when it differs from the code. The dashboard's typed client is generated from it in Phase 7.
- [x] 6.6 Tests: httpx AsyncClient, Testcontainers, a permission-matrix test, a WebSocket test. Coverage ≥ 85%.
  - On 2026-12-22 the user chose httpx's AsyncClient where it adds something (the permission matrix, requests sent at once); the other tests keep Starlette's TestClient. Coverage was already 97 % with branches.
  - (a) The permission matrix and the live path ([ADR 0061](adr/0061-api-tests-async-and-matrix.md)): the `asgi` fixture (AsyncClient on the test's event loop, start-up and shut-down run); `test_permissions.py` calls every route as seven callers (nobody, bad, foreign, expired and refresh tokens, the viewer, the admin) and the table must name every route the app has; the same callers on `/ws/live`; a test from Redpanda through the API's own Kafka reader to a dashboard over a real socket.
  - (b) Requests at once (ADR 0061, `test_at_once.py`): five tabs refreshing one cookie (one wins, nothing revoked), five demo starts (one fault), a burst past the rate limit (exactly the limit answered), six sign-ins (two argon2 checks at a time). Each race is forced: the test holds a lock every request needs until all wait for it. Coverage with branches is 96.8 %; CI's test run fails below 85 % (`task api:cover` on the laptop).
- **Done when:** every endpoint is tested and the WebSocket streams live events.
- **Explain-back:** Why does the API log in to platform-db as its own role `platform_api` (it reads every schema and owns only `api`) rather than as the database's owner, and what could a bug in a route do in each case? A refresh token works once: when two tabs refresh with the same cookie at once, what does each get, and why is that not taken for theft when the same token coming back a minute later is? Why did the first test of that race pass even with the lock that prevents it removed? What does `/readyz` check that `/healthz` does not, and why does it not wait for the detector's and the correlator's tables?
- **Your turn:** add `GET /api/incidents/summary` for the dashboard's Overview: how many incidents there are by status and by severity, for anyone signed in, with `since` and `until` on the start as `/api/incidents` has them. In `incidents.py` its path is `/incidents/summary`: the router's prefix adds `/api` (ADR 0062). Test first in `services/platform-api/tests/test_incidents.py` (with the `rows` fixture: two open major incidents and one resolved critical give `{"open": 2, "resolved": 1}` and `{"major": 2, "critical": 1}`). Then the route, its row in `test_permissions.ROUTES` (the matrix fails until it has one), and `task api:openapi` (`task lint` fails until the document is written again). Watch what `/api/incidents/summary` matches first.

### Phase 7: Dashboard (React)

- [x] 7.1 Scaffold: Vite + React + TS + Tailwind + shadcn/ui, TanStack Query, React Router, and a typed client generated from `openapi.json`.
  - On 2026-12-23 the user chose: the typed client from openapi-typescript (types written from `contracts/openapi.json`) and openapi-fetch (calls checked against them); the API under `/api`, so the dashboard and the API share one website.
  - (a) The API under `/api` ([ADR 0062](adr/0062-api-under-api-prefix.md)): every route but `/healthz` and `/readyz`, the documentation pages too (`/api/docs`); the refresh cookie's path is `/api/auth`. Vite's dev server and nginx forward `/api` and nothing else, so the dashboard needs no CORS and its pages may have any other path.
  - (b) The scaffold ([ADR 0063](adr/0063-dashboard-scaffold.md)): `dashboard/` (Vite 8, React 19, Tailwind v4, shadcn/ui, TanStack Query, React Router 8); `src/api/schema.d.ts` written by openapi-typescript from `contracts/openapi.json` (`task api:openapi` writes both, `task lint` checks both) and openapi-fetch calls checked against it; the access token in the page's memory, one refresh with the cookie on a 401 shared by the requests refused together, signed out only when the refresh is refused; the dev server forwards `/api`, the WebSocket too, to the API (`task dashboard:dev`). A first Overview reads `/api/health`; the other pages wait for 7.2.
- [x] 7.2 Pages:
  - **Overview:** service health, log volume, anomaly score over time with the threshold line, open incidents.
  - **Live Logs:** virtualized stream with pause and filters; click a trace to see its logs across all services.
  - **Incidents:** list, and a detail page with the timeline, affected services, top templates, sample logs and the matching chaos ground truth.
  - **Templates:** catalog, frequency, first seen.
  - **Models:** versions, metrics, champion/challenger, drift charts.
  - **Chaos Lab:** run a scenario and watch detection live with a time-to-detect timer.
  - On 2026-12-23 the user chose: the charts drawn in SVG with d3-scale and d3-shape (with their type packages), rather than a chart library; @tanstack/react-virtual for the Live Logs stream. The pages come in five parts: (a) Overview, (b) Live Logs, (c) Incidents, (d) Templates and Models, (e) Chaos Lab.
  - (a) The Overview ([ADR 0064](adr/0064-overview-charts.md)): tiles for the services alerting, the open incidents, the newest minute's log lines and the newest log line; the open incidents; each service's score against its threshold, on a log axis; and the log volume a minute, over 1 hour to 7 days up to the newest minute the detector scored. The charts (`src/charts/`) have colours that follow the service (the dataviz palette, validated), breaks where a bin is missing, a crosshair and tooltip that the keyboard drives too, and a table of every number.
  - (b) Live Logs ([ADR 0065](adr/0065-live-logs.md)): the newest 200 lines from `/api/logs`, then the live feed's, newest at the bottom, each line once and at most 5,000; the feed kept open (a newer token before the old one expires, connected again after a close, the gap fetched); a list drawn only where it shows (@tanstack/react-virtual); filters by service and level in the address, and a find in the lines shown; pause by the button, by scrolling up or by opening a line; each trace's lines in every service at `/traces/<trace ID>`. Each page's code now loads when it is first opened.
  - (c) Incidents ([ADR 0066](adr/0066-incidents-pages.md)): `GET /api/incidents/{id}` names its chaos ground truth, the faults its anomalies meet by ADR 0043's rule, with when it took the first sign; `/incidents` lists them with filters in the address; `/incidents/<ID>` shows the ground truth and the time to detect, a timeline in SVG (the fault in place and its 2 minutes after, each service's unusual minutes and requests, the incident and its events), what happened to it and whether Discord was told, its services, its top templates, sample requests linked to their traces, and its error lines.
  - (d) Templates and Models ([ADR 0067](adr/0067-templates-models-drift.md)): `/templates` lists every pattern the parser learned with its lines in 1 hour, 24 hours or 7 days, found and sorted in the address, and a step line of when each was first seen; `/models` shows each registered model's versions and evaluation, the challenger against the champion, the version the detector runs, and the templates newer than a shop model's training data; `GET /api/drift/scores` gives each service's scores as shares of its threshold (median, 95th percentile, highest, alerts) over the minutes outside every chaos fault's span, in bins on the reader's clock, drawn on a log axis against the alert line. The rule of ADR 0043 is now one module in the API (`ground_truth.py`). The template mix against the training data waits for 12.1, which needs the training data's counts.
  - (e) The Chaos Lab ([ADR 0068](adr/0068-chaos-lab.md)): `GET /api/chaos/faults/{id}` gives a fault's detection by ADR 0043's rule, in SQL: the incidents that took a sign of it, the time to detect, how far the detector has judged and how many of the span's minutes it scored, and a verdict (starting, watching, detected, missed, not judged, failed); `/chaos` has a card for each scenario with Start (waiting while a fault is in place, or for the demo's 10 minutes, with a countdown), the watched fault in the address with a stopwatch from the injection to the official time to detect, the verdict, a timeline from a minute before the injection to 3 minutes after the span, the incidents that took a sign, and the recent faults; it is read again every 4 seconds while it settles and at once on the live feed's frames. Seen on the 39 recorded faults, and live on 2026-12-23 (fault 40, below).
- [x] 7.3 UX: dark and light themes; loading, empty and error states; responsive; keyboard-accessible.
  - In two parts: (a) the frame every page sits in, (b) a pass over each page: its loading, empty and error states, its keyboard use, and phone widths.
  - (a) The frame ([ADR 0069](adr/0069-dashboard-frame.md)): a Light, Dark or System switch kept in the browser, set before the first paint by `public/theme.js` (a file, so a `script-src 'self'` policy allows it) and following the system and other tabs; the sidebar kept in view from 768 px and folded into a top bar with a menu below it; "Skip to content", and the focus moved to the page when another opens; each page's own tab title; and a page that could not be shown (its code gone after an update, or an error) saying so inside the frame, with Reload and Back to the overview.
  - (b) The pages ([ADR 0070](adr/0070-dashboard-states-keyboard-phones.md)), looked at in headless Edge at 390, 760 and 1280 px, light and dark, with the API's requests held and refused: a query's part goes through `Answer`, which keeps the last answer with a dated note when a refresh fails (it had blanked the page), and offers Try again; a 503 is not retried at once (MLflow down took 9 s to say so); headings stay while a page loads; Live Logs is one Tab stop with the arrow keys between its lines (it was every line), and on a phone each line's message has a line of its own; facts two to a row and the Overview's tiles two to a row on a phone; the Incidents, Templates and Recent faults tables fold their secondary columns into a grey line while narrow.
- [x] 7.4 Tests: Vitest + React Testing Library + MSW. Production build served from an nginx image.
  - In two parts: (a) component tests, (b) the production image.
  - (a) Component tests ([ADR 0071](adr/0071-dashboard-component-tests.md)): a second Vitest project runs `*.test.tsx` in jsdom with React Testing Library (elements found by role and name) and MSW 3 answering the API and the live feed at the network, so the dashboard's own client runs; a request no handler answers fails its test. 45 tests: the frame (title, skip link, focus, menu, theme), `Answer`'s states, sign-in, a page that fails, every route's tab title, and the Overview, Incidents, an incident, Models, Live Logs (lines, live frames, the keys) and the Chaos Lab (start, watch, 503 and 404). Each of 16 planted bugs made one fail.
  - (b) The production image ([ADR 0072](adr/0072-dashboard-nginx-image.md)): `dashboard/Dockerfile` builds `dist/` in `node:24.24.0-alpine` (the type check, then Vite) and serves it from `nginx:1.30.9-alpine` as the `nginx` user on 8080, read-only with `/tmp` only and no capabilities (Compose's `dashboard`, profile `api`, http://localhost:8160). nginx gives the page at each of its paths, a missing `/assets/` file as a 404 (so an old tab's `PageError` offers Reload), hashed files cached for a year and the page never, a Content-Security-Policy of the website's own scripts, styles and connections, and `/api` with the live feed's WebSocket forwarded to platform-api (a problem 502 when it does not answer); platform-api counts sign-ins per browser from nginx's `X-Forwarded-For`. Checked in headless Edge through the image (every page, the live feed, a reload signed in, no CSP refusal) and in CI's images job.
- **Done when:** a full chaos run can be watched end to end in the UI, and the component tests pass.
  - Met on 2026-12-23, in the production image (http://localhost:8160) with the whole stack in Compose, signed in as the demo viewer: the Chaos Lab started Database outage (fault 40) at 15:59:53 IST; it was detected 41.1 s later (incident 4743ec01 opened as major at 16:00:34 and escalated to critical at 16:01:17, Discord told each time); the fault healed at 16:00:53 and the incident resolved at 16:04:23, with 7 of its anomalies meeting the fault. The Overview, Live Logs, the incident's page and the Chaos Lab followed it live, with no page error. The component tests pass in CI.
- **Explain-back:** The access token lives only in the page's memory and the refresh token in an HttpOnly cookie on `/api/auth`: what can a script injected into the page take in each case, and how was a reload at `/incidents` still signed in? When the Overview's refresh fails, why does it keep the last tiles with a dated note rather than show an error, and what tells `Answer` a stale answer from a refused one? Why does nginx answer a missing `/assets/` file with a 404, when every other unknown path gets the page? Why did the Incidents tests pass on the laptop and fail in CI, and what makes that impossible now?
- **Your turn:** write `dashboard/src/charts/time-table.test.tsx`, the first test of the table behind every time chart (ADR 0071). One test: with two series, the rows are its times, the newest first, with each series' value under its name. Another: at a time one series has no point, its cell has a dash, not a 0. Use `render` from React Testing Library with `<TimeTable caption="..." series={...} stepMs={60_000} />`, and find the rows and cells by role. Then plant a bug (take `toReversed()` out of `time-table.tsx`), watch your test fail, and put it back. (The first exercise here was the Templates page's test. Claude wrote that file in task 8.4 without noticing. To do it anyway, write your own before reading `templates.test.tsx`, then compare the two.)

### Phase 8: Cross-system testing

- [x] 8.1 Playwright end-to-end test (`e2e/`): log in → run a chaos scenario → the incident appears within budget → it resolves after the fault ends.
  - [ADR 0073](adr/0073-playwright-end-to-end.md): `e2e/tests/chaos-run.spec.ts` signs in as the admin by the form, starts a database outage in the Chaos Lab, needs "Detected" within 120 s, opens its incident (the fault as its ground truth, major or critical), and needs it resolved within 15 minutes, after the fault healed. Playwright drives the installed browser (Edge on the laptop, Chrome in CI) and downloads none.
  - `deploy/tests/test_e2e.py` runs it in the Compose test's own stack (ADR 0045), which now has the `api` profile: the dashboard on a port Docker picks, the API through its nginx only. The admin password and JWT secret are made for each run, never `.env`'s. It waits until no incident is open, then checks that the API recorded one start by the admin. `task test:e2e:ui` runs it alone; `task test:e2e` and CI's `e2e` job run both tests.
  - First run, on the laptop next to the everyday stack (2026-12-23): detected 27 s after Start (the incident's first sign 26.5 s after the injection), resolved 412 s after the fault healed; 13 minutes in all. The resolve budget was 10 minutes at first: database outages have resolved up to 636 s after healing (the storefront's alerts in quiet minutes), so it is 15.
- [x] 8.2 k6 load tests: the ingestion rate where consumer lag starts to grow, and API p95 latency. Results go to `docs/results/performance.md`.
  - In two parts: (a) the ingestion rate, (b) the API's p95 latency; tick 8.2 after (b).
  - (a) The ingestion rate ([ADR 0074](adr/0074-load-tests.md)): `task perf` runs the stack as its own Compose project (`log-anomaly-perf`), and k6 (`loadtest/src/ingest.ts`) sends the recorded busy minute's traces into `logs.raw` through Redpanda's HTTP Proxy at 125 to 4,000 lines a second, 2 minutes each, reading log-ingestor's and the detector's lag and `docker stats` meanwhile. A consumer keeps up while its lag grows by at most 5 % of what it is offered. First run (2026-12-23, [results](results/performance.md)): log-ingestor kept up to 2,000 lines a second (83 % of a core; 1,709 read at 4,000); the detector to 125, about 12 times the shop's busiest minute, and past it read fewer lines the higher the rate (42 a second at 4,000), a whole core busy: it scans every open and remembered trace after each line (`Detector._advance`).
  - The detector's fix ([ADR 0075](adr/0075-detector-due-queues.md)): what becomes final is found in heaps, with exactly the old scan's verdicts (`tests/test_queues.py`). Run again (2026-12-23): the detector kept up at every step, reading all 3,165 lines a second log-ingestor passed on at 4,000, at 14 % of a core, and caught up 50 s after the last step. Its memory is its limit now: 252 of its 256 MB at the top step, and about 1,800 lines a second held for 10 minutes (estimated).
  - (b) The API's p95 latency ([ADR 0076](adr/0076-api-latency-test.md)): after the flood, `task perf` starts platform-api, and k6 (`loadtest/src/api.ts`) signs in once as the demo viewer and asks the dashboard's 12 reads in turn at 10 to 400 requests a second, 60 s each. A rate is fast enough while every route's p95 is at most 300 ms and nothing failed or was dropped. First run (2026-12-23, 946,536 lines stored): no rate was. At 10 a second, 9 routes answered within 30 to 76 ms, but an incident's page took 1,862 ms, `templates` 1,016 ms and the rare-word search 482 ms; from 50 on, every route waited 8 to 13 s behind them, with platform-db at about 600 % CPU and at most 32 requests a second started. Those queries count over every line of a day or an incident: a fix of their own. Fixed in [ADR 0077](adr/0077-line-counts-per-minute.md): log-ingestor counts each minute's lines by service and template as it stores them, the API sums whole minutes from those counts, and a partial index holds the error lines. Second run: at 10 a second the incident's page took 34 ms, `templates` 15 ms and the rare-word search 98 ms; fast enough up to 50 a second, 86 a second started at most, with platform-api's one process now the limit.
- [x] 8.3 Contract tests for all message schemas, and an OpenAPI breaking-change check (oasdiff).
  - In two parts: (a) the message contracts, (b) the OpenAPI check.
  - (a) The message contracts ([ADR 0078](adr/0078-who-writes-and-reads-each-message.md)): `contracts/parties.json` says who writes and who reads each of the 5 messages, and each party's contract test reads it. Every reader (the detector, the correlator, platform-api) goes through its own Kafka step and must read every valid example, skip and count every invalid one, and skip the topic's other messages. Every writer's real messages (log-ingestor, the detector, the correlator) must keep the schema with the table's topic and headers. platform-api's frames must keep the contract; the dashboard must pass every framed example on unchanged, and Live Logs must draw every valid line. `test_parties.py` checks the table against the services' code (an `ast` scan of where contract models are built and parsed). `task test:contract`: 314 tests in 26 s, no Docker. Each of 15 planted bugs made one fail (one only after the correlator's test sent an event while its incident was open).
  - (b) The OpenAPI check ([ADR 0079](adr/0079-openapi-breaking-change-check.md)): `task api:breaking` compares `contracts/openapi.json` with `origin/main` using oasdiff v1.46.0's Docker image (pinned by digest, no network, only the compared files mounted), and CI runs it on every pull request against its base. Every error fails it: a route or an answer's field removed, a new required input. A route or a field is removed only after a deprecation with an `x-sunset` at least 7 days ahead, or with a line the pull request adds to `contracts/openapi-accepted.md`. 14 tests run the real image on documents made for each rule, FastAPI's own output too, and the command in a git repository of its own; each of 8 planted bugs made one fail. Run over the document's history, it reports 18 errors for #84 (every route moved under `/api`) and none for the PRs that only added routes.
- [x] 8.4 Coverage gates (Python 85%, TS 80%, Go 80%) and `docs/testing.md` describing the test pyramid.
  - Each component by its own tests ([ADR 0080](adr/0080-coverage-floors.md)): `scripts/cover.py` runs the unit, integration and contract tests in that order with coverage, then compares every component with its language's floor; CI runs it (`task test:cover`). A floor is not a target: what the tests leave out was still read, and is tested or listed with a reason. Python components stand between 94.2 % and 100 %, Go at 95.6 %, the storefront at 99 %. The dashboard went from 81 % of lines and 67 % of branches to 98.5 % and 90.9 %, with 68 new component tests; they found a time chart's tooltip starting outside a phone's screen (fixed). 24 of 25 planted bugs were caught at first, and the last after its test was strengthened.
  - [`docs/testing.md`](testing.md): what to run, the layers, and how to add a test. The root `conftest.py` gives each Python test its layer, and keeps `.env`'s settings away from every test: the first full run failed because `task` had put the user's fault token into the tests' environment, and the correlator's tests would have posted to their Discord channel next. The second failed on a race in the Collector's tests, now fixed. The third passed (2026-12-24): 40 minutes on the laptop, 1,631 unit, 618 integration, 235 contract and 2 end-to-end tests, and all 15 gates.
- **Done when:** `task test:all` (unit → integration → contract → e2e) passes locally. Done on 2026-12-24, in 40 minutes.
- **Explain-back:** The correlator's own tests pass and the detector's own tests pass: what can still be broken between them, which test finds it without starting either one, and why does the end-to-end test not make that test unnecessary? In the first load test the detector read _fewer_ lines a second the more it was offered: what in its code did that, and why is a growing consumer lag a better sign that a service cannot keep up than its CPU? A component is at 98 % coverage: name a bug its tests can still miss, and say what planting bugs tells you that the percentage does not. The Collector's tests failed on a busy laptop after waiting 30 s: why would waiting 5 minutes not have helped?
- **Your turn:** add one case to a message contract. No example says that an anomaly with a negative number of `errors` is invalid. Write `contracts/examples/anomalies/invalid/errors-negative.json` (start from `lines-negative.json`, and break only one thing). Before you run anything, write down which components' tests will pick your file up without a change to their code; then check with `uv run pytest -m contract services libs -v -k errors-negative`. Next, plant a bug: take `minimum` off `errors` in `contracts/anomalies.schema.json`, run `task contracts:generate`, and see who fails. Put the schema back, generate again, and make sure `git status` shows only your file. Then answer: what else could be wrong with an anomaly that a JSON Schema cannot say, and where in the code would you check it?

### Phase 9: CI/CD (GitHub Actions)

- [x] 9.1 `ci.yml` on PRs: path filters per component; lint, typecheck, unit tests, coverage summary; Docker build without push.
  - [ADR 0081](adr/0081-ci-runs-what-a-change-can-affect.md): a first job (`scripts/affected.py`) works out which components a pull request can affect from the code's imports, and the rest of the run follows: their tests with their coverage floors, the images, and the end-to-end tests when something the platform is made of changed. A file it cannot place affects everything, and `main` always runs everything. The run's summary page says why each component runs, and has the coverage table. The last job, `ci`, fails when any job did, so that a skipped job never passes for a green one (9.6 requires it).
  - Checked against what the tests do: in a full run, no test ran code or opened a file of another component that the script does not account for. 14 planted bugs, all caught.
- [x] 9.2 `integration.yml`: start the Compose stack, run integration and Playwright tests, upload traces when a test fails.
  - [ADR 0082](adr/0082-one-outage-for-the-end-to-end-tests.md): `ci.yml` calls `integration.yml` as its job `e2e`, and it can be started by hand. The two end-to-end tests share one database outage, which the browser starts: one test says whether the dashboard showed it, the other whether platform-db holds its incident. On the laptop that takes 11.5 minutes instead of 20.5 (2026-12-24). Python's integration tests stay in the `test` job, where their coverage counts with the unit tests'.
- [x] 9.3 `ml.yml`:
  - When `ml/` changes: train and evaluate on the fixture data, with an **F1 quality gate**.
  - Weekly: run the full HDFS benchmark (dataset cached) and post the results to the job summary.
  - [ADR 0083](adr/0083-quality-gate-for-the-models.md): `task ml:gate` trains on a real sample of 0.7 MB in 30 s and fails if a model is worse than recorded: 2,041 HDFS sessions with every template of the full log, and the shop's minutes, so that the platform's own window models are gated too. `ci.yml` calls it as its job `ml`. The benchmark (3 minutes of training on GitHub's machine) runs on Mondays and fails when a model is more than 0.02 of F1 below the published result. 12 planted mistakes: 11 caught by the gate, the other by unit tests.
- [x] 9.4 `security.yml`: CodeQL, Trivy (images and infrastructure-as-code), gitleaks. Pin third-party actions to commit SHAs.
  - [ADR 0084](adr/0084-security-scans.md): `ci.yml` calls `security.yml` as its job `security`, and it runs on Mondays. A pull request fails on a secret, on an unsafe setting, and on a high or critical vulnerability that has a fix. `task security` runs the same scans on the laptop. The scanners are containers pinned by digest, without a network, a token or access to Docker, since Trivy's own Actions were taken over in March 2026. Every Action is pinned to a commit (a test checks it).
  - The first scan found such vulnerabilities in 8 of the 10 images, all in Linux packages of the base images and in npm. The images now install the updates of the day they are built, and all 10 pass. 14 planted mistakes, all caught.
- [x] 9.5 `release.yml` on main:
  - Build **amd64 + arm64** images (the Oracle free VM is ARM).
  - Push to GHCR tagged with the git SHA; generate an SBOM and sign with cosign (keyless).
  - A bot commit bumps the image tags in `deploy/`.
  - release-please maintains the CHANGELOG.
  - [ADR 0085](adr/0085-signed-images.md), [guide](releasing.md): after CI passed on `main`, `release.yml` builds the 10 images on a machine of each processor, scans, pushes and signs them, in about 5 minutes. The bot's commit goes to a branch of its own, `deploy`, since `main` takes pull requests only. On Mondays the current commit is built again for its packages' updates. `task release:verify` checks the signatures without an account, and `task release:contents -- detector` lists what is in an image. CI now builds and starts the images on arm64 too.
  - Tried from its branch on the real registry: a stranger could verify all 10 images, and those signed by another branch were refused. 16 planted mistakes, all caught.
- [x] 9.6 Branch protection requires the ci and integration checks.
  - [ADR 0086](adr/0086-one-required-check.md): `main` requires one check, `ci`, which waits for every other job, the end-to-end tests included. What CodeQL finds was outside it. A new job, `code`, waits for the findings of all four languages and fails on a serious one that the pull request adds. GitHub's own check for that is missing when no code changed, and counts as passed before every language was read. 19 planted mistakes, all caught.
- **Done when:** a PR runs the full pipeline in about 15 min or less, and merging publishes signed images. Done on 2026-12-24: pull request 112 ran everything in 11 min 49 s, and the first release took 6 minutes.
- **Explain-back:** On GitHub a skipped job counts as passed: how could a pull request that tested nothing have been merged, and what does the job `ci` do about it? A published image is named by a tag and a digest: what does each say, which one does Monday's rebuild change, and how is that related to pinning an Action to a commit? The images are signed, yet nobody keeps a key: what exactly does the signature prove, why was an image signed by the same workflow on another branch refused, and what does it not say about the image? The quality gate trains on 0.7 MB in 30 seconds: what can it catch, and what can only the weekly benchmark see?
- **Your turn:** write `.github/workflows/verify.yml`, which checks every Wednesday, and when started by hand, that the published images are still ours. Today nobody looks again after a release. One job, about 25 lines: check out the repository, then run `python3 scripts/release.py verify`. Before you run anything, write down which rights the job needs (it reads public images, and writes nothing), and which test fails if you write `actions/checkout@v7`. Then check with `uv run pytest scripts/tests/test_workflows.py`, and try exactly that mistake to see it. Open a pull request and look at which jobs run: say why a file of 25 lines starts all of them (`task affected` tells). After the merge, start it once from the Actions page. Then answer: the workflow is green every week, so what could still be wrong with an image in the registry?

### Phase 10: Kubernetes (local k3d)

- [x] 10.1 Harden the Dockerfiles: multi-stage, slim, non-root, read-only root filesystem where possible.
  - [ADR 0087](adr/0087-containers-that-change-nothing.md): every image ends with a numbered user, since Kubernetes cannot tell from a name that it is not root. In Compose, all 16 services that run our images have a read-only file system, a `/tmp` in memory and none of root's rights, so the end-to-end test proves that they work that way. 13 planted mistakes, all caught.
- [x] 10.2 Helm: one chart per service plus an umbrella chart, with `values-local.yaml` and `values-prod.yaml`. Each includes:
  - Probes, resource requests and limits
  - HPAs for the API and the ingestor
  - PodDisruptionBudgets and NetworkPolicies
  - (a) The library chart and the shop ([ADR 0088](adr/0088-helm-charts.md)): one template holds the rules for every service, a service's chart is its settings. Two umbrella charts instead of one, `shop` and `platform`, each with its own namespace. The tests compare the charts with Compose, and the network rules with the addresses in the settings. 25 planted mistakes, all caught. Tried on k3d: a purchase went through, every call that no chart names was refused, and replacing two services under load lost no request.
  - (b) The platform's five services ([ADR 0089](adr/0089-the-platforms-charts.md)). Only the API is scaled and has a PodDisruptionBudget. The ingestor is not, unlike planned: it must run alone, and one keeps up with 2,000 lines a second. It, the detector and the correlator stop before the next one starts, because their lock in the database is lost when the database restarts. 42 planted mistakes, all caught. Tried on k3d with the running stack's live lines: none was lost while the services were replaced, and replacing the API under load failed no request.
- [x] 10.3 Stateful parts:
  - Postgres and Redpanda as StatefulSets with PVCs.
  - MLflow (artifacts on a PVC) as **ClusterIP only, not exposed**.
  - The OTel Collector as a DaemonSet.
  - (a) What keeps data ([ADR 0090](adr/0090-stateful-services-on-kubernetes.md)): the three databases, Redpanda and MLflow as StatefulSets with a disk each, Toxiproxy, and a Job for Redpanda's topics, all from the same library chart. 45 planted mistakes, all caught. Tried on k3d with the running stack's live lines: nothing was lost when all five pods with a disk were deleted, killed, or removed with their release, and a broken update of a database can be taken back.
  - (b) What moves the lines ([ADR 0091](adr/0091-the-collector-on-kubernetes.md)): the Collector as a DaemonSet in a namespace of its own, the only one whose pods may see the machine, with the same configuration as in Compose, and the shop's traffic. 41 planted mistakes; one was missed and has a test now. Tried on k3d with the cluster's own traffic, every line compared with the log files: none was lost when the shop was replaced, the Collector killed or removed, or Redpanda away for 6.5 minutes. That last trial first lost 254 lines: the Collector gave up after 5 minutes, in Compose too, which is corrected.
- [x] 10.4 Prometheus and Grafana via Helm, with dashboards and alert rules from `observability/`. chaos-controller gets RBAC that only allows deleting pods in the shop namespace.
  - (a) The chaos controller ([ADR 0092](adr/0092-the-chaos-controller-on-kubernetes.md)): a crash deletes the service's pods, and Kubernetes lets it list and delete pods in the namespace `shop` and nothing else. The test tries that permission on a real Kubernetes API. 36 planted mistakes, all caught. Tried on k3d: a campaign of all six faults ran in the cluster, and the detector found all six. That first failed, because a container at its memory limit hung instead of being killed: the cluster must have no swap.
  - (b) Prometheus and Grafana ([ADR 0093](adr/0093-prometheus-and-grafana.md)), a release of their own with the same files as in Compose: 13 alerts about the platform, none about the shop, and two dashboards. The tests compare every number they ask for with the services' code, and make every alert fire. 74 planted mistakes; six were missed and have a check now. Tried on k3d: a database outage could be followed on the dashboard, and taking the detector, the API and the Collector away set off the alerts. Nobody is told of an alert yet.
- [x] 10.5 `task k8s:up`: create the k3d cluster, build and import the images, install the charts. Stay within ~8 GB, and allow the cluster no swap ([ADR 0092](adr/0092-the-chaos-controller-on-kubernetes.md)).
  - [ADR 0094](adr/0094-the-cluster-on-the-laptop.md): one command, with the passwords of `.env` and the repository's models for a new MLflow. The first run takes about six minutes; later ones replace only the services that changed. `task k8s:open` shows the pages on this machine only. 63 planted mistakes; seven were missed and have a test now. The browser's chaos test found the outage in 32 s in the cluster, but its incident did not end: see 10.7.
- [x] 10.6 CI: helm lint, kubeconform, chart-testing. Also give Trivy the rendered charts: its scan of the settings (9.4) sees only the Dockerfiles, since the library is not packed when it runs.
  - [ADR 0096](adr/0096-what-checks-the-charts.md): a real Kubernetes API reads every chart and says whether it would take it and let its pods start, which finds more than kubeconform's lists of fields could. Trivy gets the charts as Helm renders them. chart-testing is for charts that are published; ours are not. Of 12 mistakes planted in the charts, `helm lint` noticed none, the tests we had 10, and Kubernetes 11, two of them alone.
- [x] 10.7 The window model must not mind a fraction of a millisecond. In the cluster half of the storefront's answers take 0.70 ms instead of 0.46, and it called 77 % of the minutes unusual ([ADR 0094](adr/0094-the-cluster-on-the-laptop.md)). Any other machine would have the same problem, so this comes before Phase 11.
  - [ADR 0095](adr/0095-what-the-window-model-must-not-mind.md): request times count as varying by at least 5 ms. That oversensitivity had also been what noticed a silent storefront and a memory leak, so a silent minute and a line never seen in training now always alarm. In 30 hours of unseen traffic, 6 of the storefront's 1,785 normal minutes alarm instead of 145. The browser's chaos test passes in the cluster: its incident ends 198 s after the fault. A campaign there found 11 of 12 faults, half of them within 34 s; the twelfth, an outage at night, left no trace in the logs.
- **Done when:** the full platform and a chaos test work on k3d, and Grafana shows data. Done on 2026-12-29.
- **Explain-back:** On the cluster every service was ready and answered quickly, yet an incident there never ended: which number differed from Compose and by how much, why did the model mind, and why did correcting only that lose two faults? Kubernetes takes a workload whose pods ask for too much: who refuses them, when, and how does CI find out without starting one? The detector may never run twice, not even during an update, although it holds a lock in the database: what happens to that lock when the database restarts, and why may the API have several copies? A crash kills a container in Compose and deletes a pod on Kubernetes: what exactly may the chaos controller do there, and what stops it from deleting the platform's own database? A campaign's database outage in the quietest minutes of the simulated night was not noticed: would a better model have found it?
- **Your turn:** write the alert that would have told us of 10.5's surprise, `IncidentNeverEnds`: an incident has been open for half an hour. The correlator already publishes `correlator_open_incidents`, by severity. Test first, in `deploy/tests/alerts_test.yml`: an incident open for 40 minutes, which becomes worse on the way, sets it off, and one of 10 minutes does not. Then the rule in `observability/prometheus/alerts.yml`, about 8 lines, and the same in the chart's copy (`deploy/helm/observability/charts/prometheus/files/`). Check with `uv run pytest deploy/tests/test_observability.py deploy/tests/test_helm.py`, about a minute, with Docker running. Forget the copy once on purpose, and see which test tells you. Then answer: the file says that none of its alerts is about the shop. Is yours?

### Phase 11: Free cloud deployment + GitOps

- **Primary: Oracle Cloud Always Free Ampere A1** (2 OCPU / 12 GB, ARM; it was 4 / 24 until the middle of 2026). The account needs a card for verification but is not charged. Chosen on 2026-12-29: on k3d the whole platform used 2.5 GB, so it fits.
  - [ ] 11.1 Terraform `deploy/terraform/oci` creates:
    - The network (VCN, subnet), and a security list with SSH only from the user's IP and 80/443 open.
    - The A1 instance, with cloud-init installing k3s.
    - Remote state in OCI Object Storage (through its S3-compatible API).
    - The **user** creates the OCI account and API key. `terraform.yml` in CI runs fmt, validate, tflint and plan.
    - [x] (a) The files and their tests ([ADR 0097](adr/0097-the-machine-at-oracle.md), [guide](oracle.md)). `terraform test` runs them on an Oracle that is made up: nothing that costs money, only the web open to everybody, and no update that replaces the machine with its databases. Unlike planned, the state is in Terraform's own storage for Oracle, which has a lock, and CI runs no `plan`: that would need a key to the account at GitHub. 28 planted mistakes; ten were missed at first and have a test now.
    - [ ] (b) Make the machine, once the user has an account. Put off on 2026-12-30: the account needs a credit card. Everything else is ready for it.
  - [x] 11.2 A free DuckDNS subdomain (or a GitHub Student Pack domain). cert-manager with Let's Encrypt for HTTPS; Traefik ingress (built into k3s).
    - Done ([ADR 0098](adr/0098-the-way-in-from-the-internet.md)): Traefik fetches and renews the certificate itself, so there is no cert-manager. Only the dashboard is public, and each visitor keeps their own limit for signing in. Tried on k3d with Let's Encrypt's test server; the owner sets the real name once there is a machine ([guide](oracle.md)). The tests render Traefik's own chart with our settings: it had left one out without a word. 36 planted mistakes, all noticed.
  - [x] 11.3 Argo CD, set up app-of-apps in `deploy/argocd`, syncs the charts from `main` and the images from the branch `deploy` (ADR 0085). Secrets go in the repo encrypted with Sealed Secrets (check the image is still published).
    - [x] (a) Argo CD ([ADR 0099](adr/0099-argo-cd.md)). Unlike planned, charts and images are both from the commit that the branch `deploy` names, so they always fit together. Tried on k3d with this repository on GitHub: what is changed by hand is put back within 3 seconds, a step back is one commit, and a release that forgets a chart deletes nothing. 34 planted mistakes; one was missed at first and has a test now.
    - [x] (b) Sealed Secrets ([ADR 0100](adr/0100-sealed-secrets.md)), and the owner's commands `task server:install`, `seal`, `models` and `open` ([guide](oracle.md)). Its image is still published, also for ARM. Tried on a new k3d cluster with the real commands: Argo CD refused the entry for the passwords, which every test had passed, and has a test now. The commit hook took the encrypted passwords for real ones, and knows them now. 35 planted mistakes; one was missed at first.
    - [x] (c) The server runs only images that our release signed ([ADR 0101](adr/0101-only-our-images.md)), and seven of other people that are named with their version. Kyverno checks each one before it starts. Tried on k3d with the published images: all 20 programs were allowed, and 16 attempts to get something else in went as wanted. Two gaps were found and closed: a list of contents passed as a signature, and `kubectl debug` was not checked. 43 planted mistakes, all noticed.
  - [x] 11.4 A nightly `pg_dump` CronJob backs up to OCI Object Storage.
    - Done ([ADR 0102](adr/0102-nightly-backups.md), [guide](oracle.md)): one job for each of the two databases, and `task server:restore` for the way back. The server's address for the bucket only takes files, so nobody can read or delete a backup from there. Tried on k3d by deleting the whole cluster: in a new one everything was back 33 seconds after the command. The trial found that the job would have failed every night, and that the first way back did not work. 58 planted mistakes; two were missed at first. The bucket itself is made together with the machine.
  - Notes: A1 capacity can be unavailable in some regions, so retry. Oracle may reclaim _idle_ Always Free VMs; this platform runs continuously.
- **Fallback (no card):**
  - [x] Run the full stack locally for demos and recordings. `task share` makes a link to it that anybody can open while it runs ([ADR 0110](adr/0110-a-link-from-the-laptop.md)).
  - [x] Deploy the dashboard in **demo mode** (it replays a recorded incident via MSW) to Cloudflare Pages or Vercel, both free.
    - Done ([ADR 0111](adr/0111-a-recording-that-is-always-online.md)), on [GitHub Pages](https://surya-8143.github.io/log-anomaly-platform/), which needs no new account, and without MSW. It is the real dashboard on a recording of a real outage, and says so. 51 planted mistakes; one was missed at first.
  - Optional: a Hugging Face Space (Docker, free CPU) hosting a detector demo API.
- **Done when:** the site is live on a public HTTPS URL, a merge to main auto-deploys, and the demo viewer can watch a chaos run.
- **Explain-back:** Somebody changes a program on the server by hand, and three seconds later it is as before: who put it back, what did it compare, and how does the owner go back to yesterday's version? The passwords are in a public repository: who can read them, why is the key that opens them not backed up, and what does the owner do when the machine is lost? The server runs only images that our release signed: what exactly is compared, and why did a signed list of contents pass at first? The nightly backup would have failed every night although every test passed: what did only the trial show? And how can the server send its backups to a place where it may not read or delete them? Which small change in the Terraform files could have made Oracle replace the machine, databases included, and what prevents it?
- **Your turn:** the Terraform files refuse a machine that is too large, since that would cost money, and there is a test for it. They also refuse one that is too small, and for that there is none: remove the lower limits of `ocpus`, `memory_gb` and `disk_gb` in `deploy/terraform/oci/variables.tf`, run `task infra:check`, and everything passes. Put them back and write the missing test, `too_small_is_refused`, in `deploy/terraform/oci/tests/free_and_closed.tftest.hcl`, about 9 lines, next to `more_than_the_free_part_is_refused`. It needs no account and takes a few seconds. Then remove one limit at a time and see it fail each time. Then answer: you could ask for 1 GB of memory in the test, or for 5. Both are refused. Which one notices more mistakes?

### Phase 12: MLOps loop (drift + retraining)

- [x] 12.1 Drift signals:
  - Rate of new templates
  - Shift in the template distribution (Jensen–Shannon divergence against the training data)
  - Shift in the anomaly-score distribution
  - Each becomes a Prometheus metric, a Grafana panel and an alert.
  - Done ([ADR 0103](adr/0103-drift.md)): the detector compares the last hour's lines and the last six hours' scores with what was normal in the training, which the model's file now says. Tried on 28 recorded hours: no alert, and with one more line per order an alert after three hours. When every answer of the storefront is 5 ms slower, the scores say so while there are hardly more false alarms. 65 planted mistakes; one was missed at first.
- [x] 12.2 Training data store: the detector keeps sampled sequences and windows. A sample counts as "normal" only if it overlaps no chaos ground truth and no incident.
  - Done ([ADR 0104](adr/0104-training-data.md)): two tables in platform-db with every minute the detector judged, counted, for four weeks (200 MB). Nothing is sampled, as the shop has only about 20 kinds of request. `task ml:training-data` reads them and says which minutes are normal. Models trained on them are the same as models trained on the log lines. For 12.3: leaving out the incidents made one of three services' models stricter (5.0 false alarms an hour instead of 3.1), so the gate has to notice that.
- [x] 12.3 Retraining CronJob (weekly, plus a manual admin trigger):
  - In four parts: (a) training a challenger and the gate, (b) shadow mode and promotion, (c) the image and the CronJob, (d) the admin's button and the history in the dashboard.
  - (a) Done ([ADR 0105](adr/0105-retraining-and-its-gate.md)): `task ml:retrain` trains both models on the minutes the detector kept and lets each challenger and its champion judge the same minutes. It passes if it is as good in F1 and in false alarms, and better in one of them. Unlike planned, minutes of incidents without errors count as normal. With them left out, a new model repeated every false alarm of the old one (5.5 an hour); with them it made 2.4.
  - (b) Done ([ADR 0106](adr/0106-shadow-mode-and-promotion.md)): the detector lets the challenger judge every finished minute after its own work is done, and stores what it would have said. Nobody is alerted by it. After 24 hours of minutes `task ml:promote` compares both on what really happened: a challenger that is as good becomes the champion, and the detector switches without a restart. If not, it is dropped with the reason. Every step is a model event. The first whole trial ended on 31 December 2026: 1.5 false alarms an hour against the champion's 3.45, so version 5 of `shop_windows` took over.
  - (c) Done ([ADR 0107](adr/0107-the-retraining-by-the-clock.md)): a new image, `retraining`, and two timed jobs in the cluster. One retrains each Sunday, the other looks each hour whether a trial is over. Only one works at a time. Both wait for the network's rules, which let a new pod through some seconds late.
  - (d) Done ([ADR 0108](adr/0108-retraining-on-request.md)): the admin's button "Retrain now" on the page "Models", and there the history of every retraining: who asked for it, how long it took, and what came of it, also when there was too little to learn from. The API, which faces the internet, gets no right to start programs. It only writes the wish down, and a third job looks for one every five minutes.
  - Build the dataset and train a challenger.
  - Evaluate it on held-out data and the last chaos campaign.
  - **Gate:** it must beat the champion's F1 without more false alarms per hour, and stay within the latency budget. (Now: as good in both and better in one, ADR 0105.)
  - Then 24 h in **shadow mode** (it scores but sends no alerts), then promotion to `champion`, and the detector hot-reloads.
  - Every decision is logged as a model_event and shown in the dashboard.
- [x] 12.4 Tests: unit tests for the gate logic; an integration test that a promotion makes the detector switch versions.
  - Done: both came with 12.3, the second with a real MLflow, a real decision and a running detector. To see what they are worth, a script changed every comparison, sum, number and condition in the code that decides about a model, one at a time: 140 changes. Twelve were not noticed. Two of them mattered: no test had two faults in one trial, and a day has several. All 140 are noticed now.
- **Done when:** a retrain runs end to end in the cluster and the model history shows up in the UI. (Shown on k3d on 2026-12-30, started by the button: [ADR 0108](adr/0108-retraining-on-request.md).)
- **Explain-back:** The retraining counts the minutes of most incidents as normal traffic: what happened to the new models without them, and why did leaving them out look like the careful choice? In the exam a new model has to be _better_ than the champion, and after its day of silent watching only _not worse_: why not the same rule twice, and what could go wrong with either one alone? A model that alerts in every minute catches every fault: which numbers in the gate give it away? The button does not start the retraining: what does it do, why does the API not simply start a job, and how does the job know that a wish was answered already? The weekly and the hourly job never work at the same time: what could happen if they did, and what becomes of their lock when a pod is killed? The drift alert and the gate look at different things: name a change in the shop that sets off the first one while the model is still as good as before.
- **Your turn:** a test for a rule of the gate that no test states yet: _to notice one more minute of a real fault never hurts a new model._ Write it in `ml/tests/test_gate.py`, about 8 lines, next to `test_one_more_false_minute_never_helps`, which is its opposite: Hypothesis makes up the minutes in which the champion and the challenger alerted, and you add one minute of a fault that is asked. If the challenger passed without it, it must pass with it, by `decide` and by `confirm`. Before you run anything, write down which two marks can change and in which direction. Check with `uv run pytest ml/tests/test_gate.py`, a few seconds. Then plant a mistake: let `examine` count every minute near a fault as a false one (`false_around=len(near)`), look at the example that Hypothesis shows you, and at which other tests notice. Take the mistake out again. Then answer: which other minutes could a model alert in without being marked down, and why is that right?

### Phase 13: Resume polish

- [x] 13.1 README:
  - A pitch, the live URL, and a 60-second demo video or GIF (chaos → detection)
  - A Mermaid architecture diagram
  - Results tables (HDFS benchmark, chaos evaluation, performance)
  - Quickstart: `task setup && task up` (now `task setup` and `task k8s:up`, which brings the models too)
  - Done. The URL is that of [a recording](https://surya-8143.github.io/log-anomaly-platform/) (phase 11's fallback) until there is a machine (11.1 b). The recording is a real outage in the end-to-end test's own stack, with real times. Every number comes from `docs/results`. The old page said that all five models judge the live logs; it is two, and the page says so now.
- [x] 13.2 `docs/`: architecture, ADRs (why Redpanda, Drain3, ONNX, k3s, Argo CD…), runbooks, model cards.
  - Done: an [index](README.md), the [architecture](architecture.md), an [overview of all decisions](adr/README.md) with the ten questions people ask most, what to do for [each alert](runbooks/alerts.md), and a [card for the shop's two models](model-card-shop.md). `task lint` checks that no link inside the repository leads nowhere, and that no decision and no alert is left out; two links were broken. 21 planted mistakes, all noticed.
- [ ] 13.3 `docs/interview-prep.md`: built from every phase's explain-back questions, with the user's own answers.
- [x] 13.4 Resume bullets with **real numbers**, each from `docs/results` or [testing.md](testing.md):
  - _"Built a platform that detects incidents from logs in real time (Python, TypeScript, Go; FastAPI, React, Redpanda, Postgres). It found 23 of 24 injected faults, half of them within 35 seconds, with one false incident in 3.6 hours."_
  - _"Trained and compared four unsupervised models on the public HDFS benchmark (575,000 log sessions): PCA reached an F1 score of 0.98, a small transformer 0.92, an LSTM 0.83. For the live system, picked PCA and a pattern lookup after they matched or beat the more complex models on real faults."_
  - _"Designed a streaming pipeline (OpenTelemetry, Redpanda, Postgres) that keeps up with 2,000 log lines a second on one laptop, and neither loses a line nor stores it twice after a crash."_
  - _"Automated retraining: a new model has to beat the current one on past faults, then run silently beside it for a day before it takes over."_
  - _"Set up CI/CD with 3,500 automated tests, browser end-to-end tests, model quality gates and signed container images for x86 and ARM, and GitOps deployment with Helm, Terraform and Argo CD, tested on a local Kubernetes cluster."_
  - Once the server runs (11.1 b), the last one can say "deployed" and end with the address.

## Things only the user can do

- Create the GitHub account and run `gh auth login`.
- Create a Kaggle account and verify a phone number; upload the dataset and run the notebook.
- Create a Discord server and webhook.
- Create the Oracle Cloud account (card verification), the OCI API key and the DuckDNS account.
- Enter every secret themselves: GitHub Actions secrets, `.env`, Sealed Secrets.
- Approve dataset downloads and make the design decisions.

## Verification (end to end)

- **Local:**
  - `task setup` → `task up` → open the dashboard → run `db_outage` from Chaos Lab.
  - The incident opens within the time-to-detect target and a Discord alert arrives.
  - It auto-resolves after the fault ends.
  - _Shown on 2026-12-23, see Phase 7: detected after 41 s, Discord told each time, resolved. And in the README's recording of 2026-12-30: after 26 s._
- **Tests:**
  - `task test:all` passes: unit, integration, contract, e2e.
  - `task perf` writes the performance report.
  - `dvc repro` reproduces the benchmark numbers (small variance is fine).
  - _CI runs all layers for every change on `main`. The full benchmark runs each week and is compared with the published numbers, last on 2026-12-28. The load tests ran on 2026-12-23._
- **CI/CD:**
  - A PR gets all checks green.
  - Merging pushes signed multi-arch images to GHCR.
  - Argo CD shows Synced/Healthy, and the public URL updates.
  - _All shown but the public URL, which needs the machine (11.1 b). Argo CD was tried on k3d with this repository, see 11.3._
- **Cluster:**
  - All pods are Ready and the Grafana dashboards have data.
  - A retrain job completes and the model history updates in the UI.
  - _Shown on k3d: the first on 2026-12-29 (Phase 10), the second on 2026-12-30 (Phase 12)._

## Stretch ideas (after Phase 13)

- A trace backend (Jaeger or Tempo) with incidents linked to traces.
- Root-cause ranking (which service most likely caused the incident).
- SHAP explanations for the window model.
- Multi-tenant support.
