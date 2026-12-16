# 26. log-ingestor: each line templated, stored once in Postgres, and passed on to logs.parsed

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

The OpenTelemetry Collector puts the shop's log lines into `logs.raw` as OTLP JSON (ADR 0024). The rest of the platform needs them in two other forms:

- **Stored and searchable**, for the dashboard (Phase 6) and for building training data from the shop's own logs (task 5.2). Queries look up one service's lines over time, one template's lines, or one trace.
- **Templated, as a stream**, for the live detector (Phase 5). Each line needs its Drain3 template ID, from the same parser that `ml/` used for HDFS (ADR 0025), so that models see the same kind of input in training and live.

Forces:

- **Anything can stop at any moment.** The process can crash, Docker can restart, Postgres or Redpanda can go away. Redpanda delivers at least once: a batch that was not marked as read is read again.
- **Drain3 learns in memory.** A restart must not forget templates, nor give a known message a new ID.
- **The laptop's budget.** 16 GB RAM, a default stack under about 6 GB, $0 (no hosted database or stream processor).

## Decision

**One Python service, `services/log-ingestor`, reads `logs.raw` in batches. For each batch it finds every line's template, stores the lines, templates and parser state in Postgres (`platform-db`) in one transaction, sends the lines to `logs.parsed`, and only then marks the batch as read.** A line's ID is a hash of its content, so a batch read twice is stored once.

### From a record to an event (`events.py`)

- One OTLP record becomes one flat event:
  - `service`, `time` (ns), `severity`, `message` (the shop's `msg`);
  - `attributes`: the line's other fields, with OTLP's type wrappers removed;
  - `trace_id`, `span_id`, and `stream` (stdout or stderr).
- **Event ID:** the first 32 hex characters (128 bits) of the SHA-256 of the event's fields, as JSON with sorted keys. The same line always gets the same ID; any difference (one field, 1 ms, another trace) gives another.
- **Cleaning what Postgres would refuse.** One bad line, stored as is, would fail its batch again after every restart.
  - The Collector's JSON parser makes every number a float (`502.0`). Whole numbers become integers again.
  - NaN and infinity become text.
  - NUL characters, and halves of UTF-16 pairs, become `�`.
  - Over-long service names and levels are cut to their column's size.
  - A trace or span ID that is not lowercase hex of the right length is dropped.
- **Skipping what cannot be read.** A record without a time, or a message that is not OTLP JSON, is counted in a metric, logged as a warning, and skipped, instead of stopping the pipeline.

### Templates and the parser's state (`templates.py`)

- The parser is `TemplateParser` from `libs/log-templates`, with the masks and Drain settings tuned on HDFS (ADR 0003, 0025).
- **IDs and texts.** A template's ID never changes. Its text can grow more general as Drain sees more messages (`refresh for north` → `refresh for <*>`). `log_templates` keeps each ID's latest text.
- **The state goes with the batch.** Drain3 hands over its whole state (zlib-compressed, about 1 KB here) whenever a template is created or changes. The ingestor writes that state in the same transaction as the batch that changed it. After a crash, the parser starts from the state of the last stored batch; that batch, read again, gets the same template IDs.

### The database (`store.py`, Alembic migration 0001)

- `log_events` is split into **one partition per UTC day** (`RANGE (time)`), so retention (task 4.5) can drop whole days instead of deleting rows.
  - The ingestor creates a day's partition when the day first appears (`CREATE TABLE IF NOT EXISTS … PARTITION OF`), inside the batch's transaction.
  - It remembers the days it made only after that transaction commits.
- **Primary key `(time, event_id)`:** a partitioned table's keys must include the partition column. Inserts use `ON CONFLICT DO NOTHING RETURNING`, which also counts how many lines were new.
- **Indexes** (they apply to every partition, also to later ones):
  - `(service, time)`;
  - `(template_id, time)`;
  - `trace_id`, only where there is one.
- `log_templates` (ID, text, first seen, updated) and `parser_state` (a single row).
- **One writer at a time.** The ingestor holds a Postgres advisory lock while it runs; a second one logs "waiting for the writer lock" and waits. Two ingestors would each learn templates in their own memory, and give one message two IDs.

### The loop (`runner.py`)

1. **Read** up to 100 Kafka messages, or what arrives within 500 ms. The Collector already waits up to 1 s to fill a message.
2. **Parse and store** the batch: one transaction.
3. **Send** each line to `logs.parsed`:
   - as JSON, keyed by service, so one service's lines stay on one partition, in order;
   - with an idempotent producer and zstd compression.
4. **Wait** until Redpanda has confirmed every line (`flush`). If any was refused or unconfirmed after 30 s, stop.
5. **Mark the batch as read:** commit the offsets, synchronously.

If the process dies anywhere before step 5, the batch is read again. Postgres skips the lines it already has, and `logs.parsed` may get them twice: **its readers must drop repeats by `event_id`** (at least once).

### Failures, metrics, deployment

- **Crash-only.** On any database or Kafka error the ingestor writes one `ingestor failed` line and exits with code 1. Compose (`restart: unless-stopped`), and later Kubernetes, start it again. Connection trouble that librdkafka retries by itself is only a warning.
- **Metrics** on `:8110/metrics`:

  | Metric                                      | Type      | What it shows                                                       |
  | ------------------------------------------- | --------- | ------------------------------------------------------------------- |
  | `ingestor_records_total{service}`           | counter   | lines read; logs per second is `rate(ingestor_records_total[1m])`   |
  | `ingestor_events_stored_total`              | counter   | lines new to the database (a re-read batch adds nothing)            |
  | `ingestor_templates_created_total`          | counter   | new templates                                                       |
  | `ingestor_rejected_records_total`           | counter   | unreadable records that were skipped                                |
  | `ingestor_rejected_messages_total`          | counter   | messages that were not OTLP JSON                                    |
  | `ingestor_parse_seconds`                    | histogram | time to find one line's template                                    |
  | `ingestor_batch_seconds`                    | histogram | time for one batch, from parsing to marking it as read              |
  | `ingestor_consumer_lag_messages{partition}` | gauge     | messages in `logs.raw` not marked as read yet (refreshed every 5 s) |

- **Compose** (profile `pipeline`):
  - `platform-db`: `postgres:17-alpine`, 256 MB, published on `127.0.0.1:5434`.
  - `ingestor-migrate`: runs once, before the ingestor.
  - `log-ingestor`: 256 MB, metrics published on `127.0.0.1:8110`.

  The ingestor's own log lines carry no Compose label, so the Collector leaves them out: no loop.

- **Kafka client:** `confluent-kafka` 2.16 (librdkafka): the maintained client with an idempotent producer, and type hints.

## Consequences

Measured on the laptop, with the shop and k6 running:

- **Catching up:** the first start read the 25,540 lines already in `logs.raw` (90 minutes of traffic) in about 21 s of batch work: about 1,200 lines per second. Finding a template takes about 21 µs per line.
- **Delay:** from a line being written to it being stored, 1.2 s at the median and 2.0 s at p95 (390 lines over one minute). Most of that is the Collector's 1 s batch.
- **Resources:**
  - The ingestor uses 88 MiB and under 1 % of a core; `platform-db` uses 64 MiB. The image is 287 MB.
  - Postgres needs about 600 bytes per line, with indexes: about 250 MB per day at today's traffic. Task 4.5 decides how many days to keep (ADR 0028: 7).
- **Nothing twice:** after rewinding the consumer group to the start, all 25,696 lines were read again. Only the 138 lines written since were stored, and the 22 templates kept their IDs and texts.
- **Nothing lost:** with `platform-db` stopped for 20 s, the ingestor stopped and restarted 3 times, one line each time, then went on. Afterwards, every one of the 26,638 records in `logs.raw` was in `platform-db` exactly once.

What becomes harder, or needs looking after:

- **One ingestor.** About 1,200 lines per second, far more than the shop writes. More would need templates shared between processes (a template service), not just more consumers.
- Two lines that are identical in everything (service, millisecond, fields, trace) count as one. The shop's lines carry a request ID and a trace ID, so this does not happen in practice.
- `logs.parsed` can hold repeats after a crash. The detector (Phase 5) must drop them by `event_id`.
- If a day's partition is dropped while the ingestor runs, its next line for that day fails once; the restart makes the day again. Task 4.5 should drop only days well past what `logs.raw` keeps (1 day): no line for those days can still arrive. (ADR 0028: the ingestor drops old days itself, so this cannot happen.)
- The `logs.parsed` message is a de-facto contract until task 4.4 writes it down as a JSON Schema.

## Alternatives considered

- **Kafka transactions (exactly once):** they cover only Kafka. The Postgres write sits outside them, so it would still need idempotent inserts. With those, plus event IDs in `logs.parsed`, the result is the same and simpler.
- **An event ID from topic, partition and offset:** it is stable when a batch is read again. But if the Collector sends a batch twice (a retry), the lines get new offsets and are stored twice. A hash of the content catches both cases.
- **The parser's state in a file:** it would not be in the same transaction as the lines. After a crash, the state and the stored templates could disagree.
- **Redpanda Connect, Kafka Connect, or a stream processor (Flink):** none runs Drain3 (Python) in the stream without a second service. Kafka Connect and Flink also need a JVM and its RAM.
- **ClickHouse, TimescaleDB or OpenSearch for the lines:** better at billions of lines, but another server and more RAM. Postgres with day partitions handles the shop's few hundred thousand lines a day.
- **`aiokafka` or `kafka-python`:** pure Python, slower, and with fewer producer guarantees. librdkafka's wheel brings everything it needs (12 MB).
