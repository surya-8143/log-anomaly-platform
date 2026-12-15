# log-ingestor

Reads the shop's log records from Redpanda's `logs.raw` (written by the OpenTelemetry Collector), and for each one:

1. turns it into one flat event with an event ID (a hash of its content);
2. finds its template with Drain3, the same parser as `ml/` (`libs/log-templates`);
3. stores events, templates and the parser's state in Postgres (`platform-db`), in one transaction;
4. passes the parsed event on to `logs.parsed`, then marks the batch as read.

A batch read twice (after a crash) is stored once; `logs.parsed` may get it twice, and its readers drop repeats by `event_id`. Design and reasons: [ADR 0026](../../docs/adr/0026-log-ingestor.md).

## Run it

- In Compose: `task up PROFILES=pipeline` starts `platform-db`, `ingestor-migrate` and `log-ingestor`.
- On the laptop: `docker compose stop log-ingestor`, then `task pipeline:ingestor`.

Commands: `log-ingestor migrate` (create or update the tables), `log-ingestor run` (until SIGTERM or Ctrl+C). Settings are environment variables (`config.py`): `KAFKA_BROKERS`, `DATABASE_URL`, `BATCH_MESSAGES`, `BATCH_WAIT_MS`, `METRICS_PORT`, `LOG_LEVEL`.

## Look at it

- Metrics: http://127.0.0.1:8110/metrics (`ingestor_*`).
- The data: `task pipeline:psql`, then for example:

  ```sql
  SELECT template_id, template FROM log_templates ORDER BY template_id;
  SELECT time, service, severity, message, template_id FROM log_events ORDER BY time DESC LIMIT 20;
  ```

- The stream: topic `logs.parsed` in Redpanda Console, http://127.0.0.1:8085.

## Tests

`uv run pytest services/log-ingestor`. The database tests use a throwaway Postgres (Testcontainers) and need Docker running. Kafka is faked here; tests with a real Redpanda come with task 4.6.
