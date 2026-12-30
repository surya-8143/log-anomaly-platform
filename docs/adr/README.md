# Decisions

Every larger decision of this project, with what was known then, what else was possible, and what followed. Such a page is called an _architecture decision record_, ADR for short. A decision that was changed later says so at its top. A new one starts from the [template](template.md).

## Read these first

The questions people ask most:

| Question                                              | In short                                                                                                   |                                                  |
| ----------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| Why Redpanda and not Kafka?                           | It speaks Kafka's protocol, so all clients work, and is one small program without a JVM. 145 MB when idle. | [0023](0023-redpanda-and-topics.md)              |
| Why Drain3 for the templates?                         | The same code can read 11 million old lines and one new one, and needs no training.                        | [0003](0003-log-parsing-and-data-format.md)      |
| Why ONNX, and how do you know the file is right?      | No PyTorch in the services. Every exported file has to give the same scores as its original.               | [0010](0010-onnx-export-and-runtime.md)          |
| Why do simple models run, and not the transformer?    | On real faults they found as much or [much more](0033-shop-window-model.md), and they are a few kilobytes. | [0034](0034-shop-trace-model.md)                 |
| How do you know that it finds outages?                | Faults are put in on purpose, and their times written down.                                                | [0043](0043-chaos-evaluation.md)                 |
| Why is an incident not opened twice, or never closed? | One at a time, and it ends by what the detector has judged, not by the clock.                              | [0041](0041-incident-correlator.md)              |
| What stops a bad new model?                           | An exam against the running one, and then [a day of silence](0106-shadow-mode-and-promotion.md).           | [0105](0105-retraining-and-its-gate.md)          |
| Why do tests not take an hour for each pull request?  | What a change can affect is worked out from the imports.                                                   | [0081](0081-ci-runs-what-a-change-can-affect.md) |
| Why k3s on one machine, and not a cluster of a cloud? | It is free, and it is what the laptop has.                                                                 | [0097](0097-the-machine-at-oracle.md)            |
| Why Argo CD?                                          | What runs is what the repository says, also after somebody changed it by hand.                             | [0099](0099-argo-cd.md)                          |

## All of them

### How the repository works

- [0001](0001-record-architecture-decisions.md) Record architecture decisions
- [0002](0002-monorepo-and-tooling.md) One monorepo, one command runner, per-language workspaces
- [0021](0021-node-24-16-or-newer.md) Node 24.16 or newer: Node 24.15 crashes at random on Windows

### Models for the benchmark

- [0003](0003-log-parsing-and-data-format.md) Drain3 for log parsing, Polars + Parquet for data, chronological splits
- [0004](0004-baseline-models-and-training-protocol.md) Baseline models: one scoring interface, normal-only training, a labelled reference
- [0005](0005-evaluation-protocol.md) Evaluation: thresholds from validation, the test split used once
- [0006](0006-experiment-tracking-and-pipeline.md) MLflow for experiment tracking, DVC for the data pipeline
- [0007](0007-data-contracts-and-property-tests.md) Data contracts with pandera, property tests with Hypothesis
- [0008](0008-eda-notebook.md) EDA notebook: logic in a module, outputs committed, run in CI
- [0009](0009-deeplog.md) DeepLog: a next-template LSTM, trained on counted windows, with an end token
- [0010](0010-onnx-export-and-runtime.md) Serve models as ONNX, checked against the originals in the pipeline
- [0011](0011-model-registry.md) Model registry: one registered detector, champion and challenger aliases, chosen by validation AP
- [0012](0012-logbert-lite-on-kaggle.md) LogBERT-lite: a masked-template transformer, trained on Kaggle's free GPU
- [0013](0013-importing-external-models.md) Importing a model trained elsewhere: check it, label it locally, log it once

### The demo shop

- [0014](0014-storefront-and-shop-log-format.md) The shop's storefront, and one log line format for every shop service
- [0015](0015-shop-orders.md) shop-orders: save the order, pay for it, and stay quick when the database is not
- [0016](0016-shop-payments.md) shop-payments: a simulated card processor with realistic noise
- [0017](0017-shop-traces-and-metrics.md) Shop traces and metrics: one trace_id across services, RED metrics at /metrics
- [0018](0018-shop-fault-hooks.md) Shop fault hooks: a silent admin API behind a token
- [0019](0019-shop-traffic.md) Shop traffic: k6 shoppers on a day's curve, one trace per request
- [0020](0020-shop-in-compose.md) The shop in Compose: small images, health checks, memory limits
- [0022](0022-shop-tests-and-coverage.md) How the shop is tested: real HTTP and a real database, coverage as a map

### The log pipeline

- [0023](0023-redpanda-and-topics.md) Redpanda in Compose: one dev node, topics made by an init job
- [0024](0024-otel-collector-docker-logs.md) The OpenTelemetry Collector sends the shop's Docker logs to logs.raw
- [0025](0025-log-templates-library.md) The template parser in its own small library
- [0026](0026-log-ingestor.md) log-ingestor: each line templated, stored once in Postgres, and passed on to logs.parsed
- [0027](0027-message-contracts.md) Message contracts: JSON Schema first, code generated for Python and TypeScript
- [0028](0028-log-retention.md) Log retention: the ingestor drops whole days, hourly
- [0029](0029-pipeline-integration-tests.md) Pipeline integration tests: the real ingestor, in a thread, against Testcontainers
- [0039](0039-progress-markers-in-logs-parsed.md) Progress markers in logs.parsed: log-ingestor says how far every partition is
- [0077](0077-line-counts-per-minute.md) Lines counted per minute, and an index of error lines

### Chaos, and measuring the detection

- [0030](0030-chaos-controller.md) The chaos controller: named faults, one at a time, with their ground truth in platform-db
- [0031](0031-chaos-campaigns.md) Chaos campaigns: seeded random faults with quiet gaps, one campaign at a time
- [0043](0043-chaos-evaluation.md) Evaluating detection with a chaos campaign: faults matched to incidents in the lines' own time
- [0066](0066-incidents-pages.md) Incidents: the chaos ground truth matched by the API, and a timeline of what happened
- [0068](0068-chaos-lab.md) The Chaos Lab: a fault's detection, judged by the API

### The shop's models

- [0032](0032-shop-dataset-export.md) The shop's dataset: keyed lines as per-trace sequences and per-service windows
- [0033](0033-shop-window-model.md) The shop's window model: PCA residual per service, compared with Isolation Forest
- [0034](0034-shop-trace-model.md) The shop's trace model: known patterns, compared with LogBERT-lite
- [0044](0044-model-behaviour-tests.md) Model-behaviour tests: the deployed models on real minutes of a campaign
- [0095](0095-what-the-window-model-must-not-mind.md) What the window model must not mind, and what it must always notice

### Detection and incidents

- [0035](0035-detector-core.md) The detector's core: whole minutes and finished traces, in the lines' own time
- [0036](0036-anomalies-and-detector-tables.md) Anomalies: one message per alert, and every scored minute in platform-db
- [0037](0037-detector-service.md) The detector service: one reader of every partition, the slowest partition's clock, and an outbox
- [0038](0038-detector-models-from-the-registry.md) The detector's models from MLflow: `champion` at start, asked again every 30 s, swapped between batches
- [0040](0040-progress-markers-on-anomalies.md) Progress markers on anomalies: the detector says how far its verdicts are
- [0041](0041-incident-correlator.md) The incident correlator: one incident at a time, resolved by the detector's progress
- [0042](0042-discord-notifier.md) Discord alerts: an outbox of incident events, sent by the correlator
- [0046](0046-model-events.md) The detector's model events: which version judged, and from when
- [0055](0055-incident-events-on-events-live.md) Incident events on events.live, from the correlator's outbox
- [0075](0075-detector-due-queues.md) The detector finds what became final in queues, not by looking at everything
- [0109](0109-a-reader-asks-for-its-place-itself.md) A reader asks for its place itself

### New models: noticing when, training, deciding

- [0103](0103-drift.md) Three numbers say when the shop has moved away from what the models learned
- [0104](0104-training-data.md) The detector keeps every minute, counted, for the models that come after
- [0105](0105-retraining-and-its-gate.md) A new model has to beat the old one before it may judge
- [0106](0106-shadow-mode-and-promotion.md) A new model watches silently for a day before it may alert anybody
- [0107](0107-the-retraining-by-the-clock.md) Two jobs in the cluster retrain the models each week and decide about them each hour
- [0108](0108-retraining-on-request.md) An admin asks for a retraining by a button, and every run is kept

### The API

- [0047](0047-platform-api-schema-and-role.md) platform-api gets its own schema and a role that can only read the others
- [0048](0048-accounts-and-passwords.md) The dashboard's accounts: argon2id passwords, an admin from .env, a demo with none
- [0049](0049-tokens-and-sign-in.md) Sign-in tokens: a short access JWT in memory, a rotating refresh JWT in a cookie
- [0050](0050-log-search-index.md) Log search: a full-text index on log_events, added by log-ingestor
- [0051](0051-reading-platform-db.md) The dashboard's reads: the API's view of other services' tables, and keyset pages
- [0052](0052-log-search.md) Log search over HTTP: GET /logs
- [0053](0053-models-from-mlflow.md) The models page's data: MLflow's registry, and the detector's own events
- [0054](0054-chaos-through-the-api.md) The Chaos Lab's faults: started through chaos-controller, with the demo's limit
- [0056](0056-live-websocket.md) The live feed, /ws/live: one Kafka reader, a queue per dashboard
- [0057](0057-errors-as-problem-details.md) The API's errors as problem details (RFC 9457)
- [0058](0058-rate-limits-and-cors.md) Rate limits in the API, and CORS by allow-list
- [0059](0059-readiness-and-metrics.md) Readiness, and the API's metrics on a port of their own
- [0060](0060-openapi-contract.md) The API's OpenAPI document, kept in contracts/
- [0061](0061-api-tests-async-and-matrix.md) API tests: httpx's AsyncClient where it adds, a permission matrix, requests at once, the live path end to end
- [0062](0062-api-under-api-prefix.md) The API under /api, so the dashboard can share its website
- [0076](0076-api-latency-test.md) The API's latency: the dashboard's reads at rising rates, on the flood's data

### The dashboard

- [0063](0063-dashboard-scaffold.md) The dashboard's scaffold: Vite and React, a client typed from openapi.json, the access token in memory
- [0064](0064-overview-charts.md) The Overview's charts: SVG drawn by hand with d3-scale and d3-shape, colour that follows the service, a log score axis, a table for every chart
- [0065](0065-live-logs.md) Live Logs: a live feed the page keeps open, lines kept once each in time order, a list drawn only where it shows
- [0067](0067-templates-models-drift.md) Templates and Models, and drift read from the scores the detector keeps
- [0069](0069-dashboard-frame.md) The dashboard's frame: theme, narrow screens, keyboard, titles and failed pages
- [0070](0070-dashboard-states-keyboard-phones.md) The dashboard's pages: their states, the keyboard, and phone widths
- [0071](0071-dashboard-component-tests.md) The dashboard's component tests: React Testing Library, MSW and jsdom
- [0072](0072-dashboard-nginx-image.md) The dashboard's production image: nginx, as its own user, on the API's website
- [0073](0073-playwright-end-to-end.md) The end to end in a browser: Playwright, an installed browser, the Compose test's stack

### Tests and checks

- [0045](0045-end-to-end-test.md) The end-to-end test: a fault in a separate Compose stack must open an incident
- [0074](0074-load-tests.md) Load tests: k6 into Redpanda's HTTP Proxy, in a project of their own, judged by lag
- [0078](0078-who-writes-and-reads-each-message.md) Who writes and who reads each message: one table, a contract test for each
- [0079](0079-openapi-breaking-change-check.md) The OpenAPI breaking-change check: deprecate before removing
- [0080](0080-coverage-floors.md) Coverage floors: each component by its own tests, and one layer for each test
- [0081](0081-ci-runs-what-a-change-can-affect.md) CI runs what a change can affect, worked out from the code's imports
- [0082](0082-one-outage-for-the-end-to-end-tests.md) The end-to-end tests share one outage, in a workflow of their own
- [0083](0083-quality-gate-for-the-models.md) A change that makes the models worse fails the pull request
- [0084](0084-security-scans.md) Security scans that fail the pull request, by scanners that can reach nothing
- [0086](0086-one-required-check.md) Merging needs one check, `ci`, and CodeQL's findings are part of it
- [0096](0096-what-checks-the-charts.md) What checks the charts

### Images and releases

- [0085](0085-signed-images.md) Every merge publishes signed images, and a branch says which are current
- [0087](0087-containers-that-change-nothing.md) Our containers can change nothing but their data

### Kubernetes

- [0088](0088-helm-charts.md) One shared chart for every service, and two releases: the shop and the platform
- [0089](0089-the-platforms-charts.md) The platform's charts: only the API is scaled, and three services never overlap
- [0090](0090-stateful-services-on-kubernetes.md) Databases, Redpanda and MLflow on Kubernetes: one pod each, with a disk that stays
- [0091](0091-the-collector-on-kubernetes.md) The Collector on Kubernetes: one pod per machine, one configuration for both
- [0092](0092-the-chaos-controller-on-kubernetes.md) The chaos controller on Kubernetes: a crash is a deleted pod
- [0093](0093-prometheus-and-grafana.md) Prometheus and Grafana: who watches the platform
- [0094](0094-the-cluster-on-the-laptop.md) One command puts everything on Kubernetes

### The server

- [0097](0097-the-machine-at-oracle.md) The machine at Oracle
- [0098](0098-the-way-in-from-the-internet.md) The way in from the internet
- [0099](0099-argo-cd.md) Argo CD installs what is published
- [0100](0100-sealed-secrets.md) The server's passwords are in the repository, encrypted
- [0101](0101-only-our-images.md) The server runs only images that our release signed
- [0102](0102-nightly-backups.md) Every night the databases are copied to a storage that the server cannot read
- [0110](0110-a-link-from-the-laptop.md) A link from the laptop
- [0111](0111-a-recording-that-is-always-online.md) A recording that is always online
