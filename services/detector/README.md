# detector

Reads the shop's parsed log lines (`logs.parsed`) and checks them against the two live models trained in task 5.3:

- **Every request (trace):** once its lines stop coming, its keys, sorted, are looked up among the known patterns of normal requests (`traces.json`, ADR 0034). An unknown pattern is an anomaly.
- **Every service-minute (window):** the minute's lines become the row the window model was trained on, and ONNX Runtime scores it (one PCA residual model per service, `windows.json`, ADR 0033). A score at or above the service's threshold is an anomaly. A silent service still gets a row.

Time comes from the lines themselves, so a replay of a recorded export gives exactly what `logad` computes from it. How and why: [ADR 0035](../../docs/adr/0035-detector-core.md).

Each anomaly goes to the `anomalies` topic and to platform-db's `detector` schema, with every scored minute ([ADR 0036](../../docs/adr/0036-anomalies-and-detector-tables.md)). One detector reads every partition of `logs.parsed`; its clock follows the partition furthest behind, and the anomalies table is an outbox, so a crash loses no anomaly ([ADR 0037](../../docs/adr/0037-detector-service.md)). Each partition is as far as its latest line or log-ingestor's latest progress marker in it, whichever is later, so a silent service's partition still moves on and one whose lines are still on their way holds the clock back ([ADR 0039](../../docs/adr/0039-progress-markers-in-logs-parsed.md)). Once a minute it also sends a progress marker to `anomalies`: every verdict up to its time is made, and its anomalies were sent before it, so the incident correlator knows which minutes were judged normal ([ADR 0040](../../docs/adr/0040-progress-markers-on-anomalies.md)).

The models are the versions MLflow's alias `champion` points at. They are fetched at start, then the alias is checked again every 30 s, and a new version is swapped in without a restart. A version whose files fail their checks is refused, and the running models stay. With MLflow down, a restart loads the versions it loaded last from its cache ([ADR 0038](../../docs/adr/0038-detector-models-from-the-registry.md)).

It also keeps what the next models learn from: every minute it judged, counted by kind of line and of request, for four weeks ([ADR 0104](../../docs/adr/0104-training-data.md)). `task ml:training-data` reads them and says which minutes were normal.

## Run it

- In Compose, with the shop, the pipeline and MLflow: `task up PROFILES=shop,pipeline,ml,detector`. The models must be registered first: `task ml:train-shop`, then `task ml:register-shop`. Their files are kept in the volume `detector-models`.
- On this machine instead: `docker compose stop detector`, then `task detector:run` (MLflow on http://127.0.0.1:5000, cache in `.cache/detector-models`).
- A new model: `task ml:register-shop` moves `champion`; within 30 s the log says `model reloaded`, and `detector_model_version` shows the new version.
- Metrics: http://127.0.0.1:8130/metrics. How far behind real time it is: `time() - detector_watermark_timestamp_seconds`.
- What it found: `task detector:anomalies`, or the `anomalies` topic in Redpanda Console (http://127.0.0.1:8085).

Settings are environment variables (`config.py`): `KAFKA_BROKERS`, `DATABASE_URL`, `REGISTRY_URL`, `MODEL_ALIAS` (`champion`), `MODEL_CACHE_DIR`, `MODEL_CHECK_S` (30), `TRAINING_DAYS` (28), `START_FROM` (`latest` or `earliest`, for a group that has read nothing yet), `METRICS_PORT` and others. `MODELS_FROM=folders` loads two folders instead (`TRACES_DIR`, `WINDOWS_DIR`), as most tests do.

## Code

| Module        | What it does                                                                                  |
| ------------- | --------------------------------------------------------------------------------------------- |
| `lines.py`    | One line as the models see it, and its key (as `logad export` builds it)                      |
| `windows.py`  | What a service wrote in a window, and the row the window model scores                         |
| `models.py`   | Loads both models from their folders and checks every file against its manifest               |
| `champion.py` | The versions `champion` points at, from MLflow's REST API, into the cache; the 30 s check     |
| `detect.py`   | The streaming core: lines in; scored windows and anomalous traces out                         |
| `training.py` | What it keeps of each minute for the next models (ADR 0104)                                   |
| `drift.py`    | How far the shop has moved from what the models learned (ADR 0103)                            |
| `verdicts.py` | Alerts as messages for the `anomalies` topic (`contracts/anomalies.schema.json`, ADR 0036)    |
| `store.py`    | The `detector` schema in platform-db: every scored window, every anomaly; the outbox and lock |
| `runner.py`   | The Kafka loop: read, judge, store, send, mark as read                                        |
| `metrics.py`  | Prometheus metrics                                                                            |
| `cli.py`      | `detector migrate` (that schema, Alembic, `migrations/`) and `detector run`                   |

## Tests

- `tests/test_parity.py` feeds the same lines to this package and to `logad` (the training code) and requires the same keys, rows, scores and alerts.
- `tests/test_service.py` runs the whole service against Redpanda and Postgres (Testcontainers) and requires the core's verdicts on the same lines. It also swaps in a champion that `logad` registers in a real MLflow while the detector runs.
- `tests/test_champion.py` covers every way the registry or a version can fail, against a fake MLflow (`FakeMlflow`), then the REST calls against a real one.
- `task test` runs them with the rest. The tests with containers need Docker. The real-MLflow tests need the stack's image (`docker compose --profile ml build mlflow`), and the real dev-set test runs only where `task ml:repro` has made its files.
