# 36. Anomalies: one message per alert, and every scored minute in platform-db

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

The detector's core (ADR 0035) gives two kinds of findings:

- a **score for every service-minute**, alerting or not;
- an **anomalous trace** for every request whose keys are not a known pattern.

Three later parts of the plan read them:

- **The incident correlator (task 5.5)** groups alerts into incidents and sends Discord messages. It needs every alert, soon after it is raised, from both models.
- **The evaluation (task 5.6)** compares alerts with the faults' ground truth in `chaos.faults` (ADR 0030), and measures the time to detect.
- **The dashboard (Phases 6–7)** shows scores over time, alerts and their causes.

Kafka already has a topic for them: `anomalies`, with 1 partition, kept for 7 days (ADR 0023). Every message on a topic has a JSON Schema contract (ADR 0027): every field required, `null` for no value, and readers drop repeats because delivery is at least once.

## Decision

**Each alert is one message on `anomalies`, with one shape for both kinds. Every scored minute and every alert is also a row in a `detector` schema in platform-db.**

### The message: `contracts/anomalies.schema.json`

| Field                    | Window (`kind: window`)                                                 | Trace (`kind: trace`)                          |
| ------------------------ | ----------------------------------------------------------------------- | ---------------------------------------------- |
| `anomaly_id`             | a hash of what was judged (below)                                       | the same                                       |
| `detected_at`            | the detector's clock when it raised it                                  | the same                                       |
| `start`, `end`           | the minute (`end` not included)                                         | its first and last line                        |
| `services`               | its one service                                                         | each service it went through, in order         |
| `trace_id`               | null                                                                    | its W3C trace ID                               |
| `score`, `threshold`     | the model's score and the service's threshold                           | null: a pattern is known or not                |
| `lines`, `errors`        | the service's lines in the minute (0 when silent)                       | the request's lines                            |
| `keys`                   | null                                                                    | its keys in time order, the first 100          |
| `unseen`                 | its 3 most common keys the service never wrote in training, with counts | its 3 most common keys no normal request wrote |
| `model`, `model_version` | `shop_windows` and its registry version                                 | `shop_traces` and its registry version         |

- **One shape for both kinds.** The correlator treats them alike: a span of time, the services, what was new. A field that does not apply to a kind is `null`.
- **The rules that differ by kind** (a window has a score, a trace has a trace ID) are not in the schema. JSON Schema could state them with `if`/`then`, but the generated Pydantic model would not check them, and ADR 0027 wants the Python and TypeScript readers to accept exactly the same messages. The writer's tests check them instead.
- **The anomaly ID** is a hash of the kind, the service or trace ID, the start, the model and its version. The same verdict made again, after a restart, gets the same ID, so the table stores it once and readers drop the repeat. A new model version's verdict gets a new ID: it is a new verdict.
- **The Kafka key** is the first service. The topic has one partition, so all alerts are in one order; the key would keep one service's alerts together if partitions were added.
- **A score too large for a float** is sent as the largest float (JSON has no infinity). A NaN score never alerts, so it is never sent.
- **The examples** in `contracts/examples/anomalies/` are real alerts from the dev set of 2026-12-16 (a database outage minute, a quiet minute just over its threshold, a failed checkout), plus a made-up silent service: none of the dev set's alerting minutes was completely silent.

### The tables: schema `detector` in platform-db

As chaos-controller does (ADR 0030), the detector migrates only its own schema, Alembic's version table included (`detector migrate`).

- **`detector.window_scores`:** one row per service and minute that was scored, alerting or not. It is about 4,300 rows a day, so no retention yet. The dashboard draws scores over time from it. The evaluation can try another threshold without running the detector again. A minute that has no row was not judged: the detector was not running, it was a warm-up, or nobody wrote anything.
- **`detector.anomalies`:** each anomaly as it was sent, one row per `anomaly_id`. Arrays and lists are Postgres arrays and JSONB.
- The time columns are `start_at` and `end_at`, because `end` is a reserved word in SQL.
- **A row is written once:** a window already scored and an ID already stored are skipped (`ON CONFLICT DO NOTHING`).

The service stores a batch's verdicts, then sends its anomalies, then marks the batch's lines as read, as log-ingestor does (ADR 0026). The anomalies table is also its outbox, so an anomaly stored just before a crash is still sent after it (ADR 0037).

## Consequences

- **Readers of `anomalies` drop repeats by `anomaly_id`,** as readers of `logs.parsed` do by `event_id`.
- **An alert carries its cause:** the keys training never saw, and for a request, its lines in order. The correlator and the Discord message can say "database error" without reading the logs.
- **The time to detect** is `detected_at` minus the fault's start. `start` and `end` are the lines' own times.
- **`model_version` is null** while the detector loads its models from folders. Loading `champion` from MLflow (task 5.4 (c)) fills it in.
- **Every alert is in two places,** the topic for whoever reacts now and the table for whoever looks later. Both come from the same message (`verdicts.py`), so they cannot differ.

## Alternatives considered

- **Two topics or two shapes, one per kind:** every reader would read and merge two streams that it then handles alike.
- **Every window score on the topic:** 3 messages a minute, nearly all normal. The correlator needs only alerts; the table keeps the rest.
- **The rules per kind in the schema (`if`/`then`, or `oneOf` with two shapes):** the generated Pydantic model would either not check them or become a union that every reader must unpack.
- **A random ID per anomaly:** a verdict repeated after a restart would look new, and the correlator would count it twice.
- **The tables in log-ingestor's schema:** each service owns its own schema and migrations (ADR 0030), so one service's migration can never break another's tables.
