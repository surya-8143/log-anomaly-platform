# detector

Reads the shop's parsed log lines (`logs.parsed`) and checks them against the two live models trained in task 5.3:

- **Every request (trace):** once its lines stop coming, its keys, sorted, are looked up among the known patterns of normal requests (`traces.json`, ADR 0034). An unknown pattern is an anomaly.
- **Every service-minute (window):** the minute's lines become the row the window model was trained on, and ONNX Runtime scores it (one PCA residual model per service, `windows.json`, ADR 0033). A score at or above the service's threshold is an anomaly. A silent service still gets a row.

Time comes from the lines themselves, so a replay of a recorded export gives exactly what `logad` computes from it. How and why: [ADR 0035](../../docs/adr/0035-detector-core.md).

| Module        | What it does                                                                               |
| ------------- | ------------------------------------------------------------------------------------------ |
| `lines.py`    | One line as the models see it, and its key (as `logad export` builds it)                   |
| `windows.py`  | What a service wrote in a window, and the row the window model scores                      |
| `models.py`   | Loads both models from their folders and checks every file against its manifest            |
| `detect.py`   | The streaming core: lines in; scored windows and anomalous traces out                      |
| `verdicts.py` | Alerts as messages for the `anomalies` topic (`contracts/anomalies.schema.json`, ADR 0036) |
| `store.py`    | The `detector` schema in platform-db: every scored window, and every anomaly               |
| `cli.py`      | `detector migrate`: create or update that schema (Alembic, `migrations/`)                  |

The tests in `tests/test_parity.py` feed the same lines to this package and to `logad` (the training code) and require the same keys, rows, scores and alerts. `task test` runs them with the rest; the SQL test needs Docker, and the real dev-set test runs only where `task ml:repro` has made its files.

Reading `logs.parsed` from Kafka and sending the anomalies come next (task 5.4 (b) in the plan), then loading `champion` from MLflow (c).
