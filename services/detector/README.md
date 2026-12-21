# detector

Reads the shop's parsed log lines (`logs.parsed`) and checks them against the two live models trained in task 5.3:

- **Every request (trace):** once its lines stop coming, its keys, sorted, are looked up among the known patterns of normal requests (`traces.json`, ADR 0034). An unknown pattern is an anomaly.
- **Every service-minute (window):** the minute's lines become the row the window model was trained on, and ONNX Runtime scores it (one PCA residual model per service, `windows.json`, ADR 0033). A score at or above the service's threshold is an anomaly. A silent service still gets a row.

Time comes from the lines themselves, so a replay of a recorded export gives exactly what `logad` computes from it. How and why: [ADR 0035](../../docs/adr/0035-detector-core.md).

Each anomaly goes to the `anomalies` topic and to platform-db's `detector` schema, with every scored minute ([ADR 0036](../../docs/adr/0036-anomalies-and-detector-tables.md)). One detector reads every partition of `logs.parsed`; its clock follows the partition furthest behind, and the anomalies table is an outbox, so a crash loses no anomaly ([ADR 0037](../../docs/adr/0037-detector-service.md)).

## Run it

- In Compose, with the shop and the pipeline: `task up PROFILES=shop,pipeline,detector`. The model folders come from `task ml:train-shop` (`ml/data/models/shop_*`), mounted read-only.
- On this machine instead: `docker compose stop detector`, then `task detector:run`.
- Metrics: http://127.0.0.1:8130/metrics. How far behind real time it is: `time() - detector_watermark_timestamp_seconds`.
- What it found: `task detector:anomalies`, or the `anomalies` topic in Redpanda Console (http://127.0.0.1:8085).

Settings are environment variables (`config.py`): `KAFKA_BROKERS`, `DATABASE_URL`, `TRACES_DIR`, `WINDOWS_DIR`, `START_FROM` (`latest` or `earliest`, for a group that has read nothing yet), `METRICS_PORT` and others.

## Code

| Module        | What it does                                                                                  |
| ------------- | --------------------------------------------------------------------------------------------- |
| `lines.py`    | One line as the models see it, and its key (as `logad export` builds it)                      |
| `windows.py`  | What a service wrote in a window, and the row the window model scores                         |
| `models.py`   | Loads both models from their folders and checks every file against its manifest               |
| `detect.py`   | The streaming core: lines in; scored windows and anomalous traces out                         |
| `verdicts.py` | Alerts as messages for the `anomalies` topic (`contracts/anomalies.schema.json`, ADR 0036)    |
| `store.py`    | The `detector` schema in platform-db: every scored window, every anomaly; the outbox and lock |
| `runner.py`   | The Kafka loop: read, judge, store, send, mark as read                                        |
| `metrics.py`  | Prometheus metrics                                                                            |
| `cli.py`      | `detector migrate` (that schema, Alembic, `migrations/`) and `detector run`                   |

## Tests

- `tests/test_parity.py` feeds the same lines to this package and to `logad` (the training code) and requires the same keys, rows, scores and alerts.
- `tests/test_service.py` runs the whole service against Redpanda and Postgres (Testcontainers) and requires the core's verdicts on the same lines.
- `task test` runs them with the rest. The tests with containers need Docker, and the real dev-set test runs only where `task ml:repro` has made its files.

Loading `champion` from MLflow, and swapping in a new one while running, comes next (task 5.4 (c) in the plan).
