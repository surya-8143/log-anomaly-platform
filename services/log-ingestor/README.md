# log-ingestor

Reads the shop's log records from Redpanda's `logs.raw` (written by the OpenTelemetry Collector), and for each one:

1. turns it into one flat event with an event ID (a hash of its content);
2. finds its template with Drain3, the same parser as `ml/` (`libs/log-templates`);
3. stores events, templates and the parser's state in Postgres (`platform-db`), in one transaction;
4. passes the parsed event on to `logs.parsed`, then marks the batch as read.

After each batch's lines, every partition of `logs.parsed` gets a progress marker: the time of the latest line read so far (header `kind: progress`, contract `contracts/logs.parsed.progress.schema.json`). A reader that reaches one has that partition's lines up to then, even a partition no service writes to ([ADR 0039](../../docs/adr/0039-progress-markers-in-logs-parsed.md)).

A batch read twice (after a crash) is stored once; `logs.parsed` may get it twice, and its readers drop repeats by `event_id`. Design and reasons: [ADR 0026](../../docs/adr/0026-log-ingestor.md).

Each `logs.parsed` message follows its contract, `contracts/logs.parsed.schema.json` ([ADR 0027](../../docs/adr/0027-message-contracts.md)). At start and then hourly, the ingestor drops the days of `log_events` older than `RETENTION_DAYS` (default 7, [ADR 0028](../../docs/adr/0028-log-retention.md)).

## Run it

- In Compose: `task up PROFILES=pipeline` starts `platform-db`, `ingestor-migrate` and `log-ingestor`.
- On the laptop: `docker compose stop log-ingestor`, then `task pipeline:ingestor`.

Commands: `log-ingestor migrate` (create or update the tables), `log-ingestor run` (until SIGTERM or Ctrl+C). Settings are environment variables (`config.py`): `KAFKA_BROKERS`, `DATABASE_URL`, `BATCH_MESSAGES`, `BATCH_WAIT_MS`, `METRICS_PORT`, `RETENTION_DAYS`, `LOG_LEVEL`.

## Look at it

- Metrics: http://127.0.0.1:8110/metrics (`ingestor_*`).
- The data: `task pipeline:psql`, then for example:

  ```sql
  SELECT template_id, template FROM log_templates ORDER BY template_id;
  SELECT time, service, severity, message, template_id FROM log_events ORDER BY time DESC LIMIT 20;
  ```

- The stream: topic `logs.parsed` in Redpanda Console, http://127.0.0.1:8085.

## Tests

`uv run pytest services/log-ingestor`. They need Docker running: Testcontainers starts a throwaway Postgres and Redpanda (Compose's images).

- `test_pipeline.py` runs the whole ingestor, in a thread, against both: lines go through, a restart goes on where it stopped, lines read again are stored once, and nothing is lost when the database fails (ADR 0029).
- `test_runner.py` checks the loop's order with a fake Kafka; the other files test one part each.
