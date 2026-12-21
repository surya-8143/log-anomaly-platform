# correlator

Reads the detector's `anomalies` topic and groups the anomalies into incidents in platform-db ([ADR 0041](../../docs/adr/0041-incident-correlator.md)):

- **One incident at a time, across services.** The first anomaly opens it, and every anomaly that comes while it is open joins it: a fault in shop-orders also shows in shop-storefront, which calls it, and one incident tells that story.
- **It resolves in the lines' own time:** once the detector has judged 3 minutes past the incident's latest anomaly and found nothing new. The detector's progress markers on the topic say how far it has judged ([ADR 0040](../../docs/adr/0040-progress-markers-on-anomalies.md)). A detector that is behind or stopped never resolves an incident early.
- **Severity only rises:**
  - critical: a service went silent, or minutes of two services alerted with error lines;
  - major: an anomaly with error lines;
  - minor: anything else.
- **Events:** each incident's `opened`, `escalated` and `resolved` are stored in order, for the Discord notifier (task 5.5 c). Until then, they are log lines (`incident opened` and so on).

An incident's ID is its first anomaly's, so reading the topic again gives the same incidents. A batch's changes are stored in one transaction before it is marked as read. After a crash, the open incident is loaded back and the batch read again, its anomalies dropped as repeats.

## Run it

- In Compose, with the detector: `task up PROFILES=shop,pipeline,ml,detector`. `correlator-migrate` creates its tables first.
- On this machine instead: `docker compose stop correlator`, then `task correlator:run` (needs `task up PROFILES=pipeline`).
- Break something: `task chaos -- db_outage` (profile `chaos`). With the detector's first anomaly, the log says `incident opened`; once it has judged 3 minutes past the last one, `incident resolved`.
- The incidents: `task correlator:incidents`, or the tables `incidents.incidents`, `incidents.incident_anomalies` and `incidents.incident_events` (`task pipeline:psql`).
- Metrics: http://127.0.0.1:8140/metrics. An incident open now: `correlator_open_incidents`. How far behind real time it is: `time() - correlator_judged_until_timestamp_seconds`.

Settings are environment variables (`config.py`): `KAFKA_BROKERS`, `DATABASE_URL`, `ANOMALIES_TOPIC` (`anomalies`), `RESOLVE_AFTER_S` (180), `START_FROM` (`latest` or `earliest`, for a group that has read nothing yet: `earliest` makes incidents of the week of anomalies the topic keeps), `METRICS_PORT` (8140) and others.

## Code

| Module         | What it does                                                                           |
| -------------- | -------------------------------------------------------------------------------------- |
| `correlate.py` | The core: anomalies and progress markers in; incidents, their anomalies and events out |
| `store.py`     | The `incidents` schema in platform-db: the open incident, repeats, the lock            |
| `runner.py`    | The Kafka loop: read, drop repeats, correlate, store, mark as read                     |
| `metrics.py`   | Prometheus metrics                                                                     |
| `cli.py`       | `correlator migrate` (that schema, Alembic, `migrations/`) and `correlator run`        |

## Tests

- `tests/test_correlate.py`: grouping, severity, resolution and a restart. A property test checks that anomalous minutes with fewer than 3 normal minutes between them are one incident.
- `tests/test_service.py` runs the whole service against Redpanda and Postgres (Testcontainers) and requires the incidents the core makes of the same topic.
- `task test` runs them with the rest. The tests with containers need Docker.
