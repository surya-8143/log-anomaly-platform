# 28. Log retention: the ingestor drops whole days, hourly

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

The platform's Postgres (`platform-db`) keeps every log line that the ingestor reads (ADR 0026). While the shop runs, that is about 250 MB per day, indexes included. Without a limit, the disk fills up.

- `log_events` is already split into one partition (a table of its own) per UTC day, so a day can be removed as a whole.
- Readers need a known window. The detector's baseline (task 5.2) is exported from 12 to 24 hours of logs, and the dashboard's log search (Phase 6) looks back over recent days.
- The ingestor creates each day's partition when that day's first line arrives, and remembers which days exist. ADR 0026 noted the risk: if another process dropped a day behind its back, its next line for that day would fail, and the ingestor would restart.
- Dropping a partition needs `log_events` to itself for a moment (an `ACCESS EXCLUSIVE` lock). If a long query is running, the drop has to wait, and every query that arrives after it waits too.

## Decision

The ingestor drops old days itself: once at start, then every hour, between two batches. **`RETENTION_DAYS`** (default 7; `LOG_RETENTION_DAYS` in `.env`) is a minimum: a day is dropped only once every line in it is older than N days. So the last N days are always there, plus part of the day before.

- **Who:** the ingestor, because it is already the only process that creates partitions (it holds the writer lock, ADR 0026). Creating and dropping happen in one thread, so they can never race, and its list of existing days stays true. A line that arrives late for a dropped day creates the day again, and the next hourly run drops it again.
- **How** (`services/log-ingestor/src/log_ingestor/retention.py` and `store.py`):
  - The day partitions are read from Postgres's catalog (`pg_inherits`).
  - Only tables named the way the ingestor names them (`log_events_YYYYMMDD`) are ever dropped. A partition made by hand under another name is left alone.
  - Each day is dropped in its own transaction, with `lock_timeout` set to 2 s. If readers keep `log_events` busy for longer, that day waits for the next run and a warning is logged, instead of queries piling up behind the drop.
- **How often:** every hour, through a small `Every` helper that the loop calls after each poll. The lag metric uses the same helper.
- **What you can see:**
  - A log line `old days dropped` (with the days and the bytes freed), or `old days not dropped yet` (a warning, when readers kept the table busy).
  - Metrics: `ingestor_days_dropped_total`, `ingestor_stored_days` and `ingestor_stored_bytes`. The last two are refreshed by each run, so once an hour.

Measured on the laptop, with a day of 300,000 lines (164 MB with its indexes):

| Removing one day                                       | Time   | Disk space afterwards                                         |
| ------------------------------------------------------ | ------ | ------------------------------------------------------------- |
| `DELETE FROM log_events WHERE time …` (row by row)     | 0.64 s | still 164 MB, until `VACUUM FULL` rewrites the table (locked) |
| `DROP TABLE log_events_20261203` (the day's partition) | 0.06 s | 0: the day's files are gone                                   |

On the running stack, with days added by hand for 20 November, 8 and 9 December (at 08:25 UTC on 16 December), the ingestor's start dropped 20 November and 8 December. It kept 9 December, whose last hours were less than 7 days old.

## Consequences

- Disk use stays bounded: at most N + 1 days of lines, about 2 GB with the default 7 days and the shop running all day. Most days the laptop runs far less.
- Nothing is deleted while the ingestor is stopped. That is fine: nothing is written either.
- Tests (`services/log-ingestor/tests/test_retention.py`, real Postgres):
  - Which days go, at the edges (a day that ends exactly at the limit goes; one that ends a microsecond later stays), plus a Hypothesis property that the last N days always stay.
  - A late line for a dropped day is stored again.
  - A partition made by hand is left alone.
  - A reader holding the table makes the drop give up rather than wait.
  - Each test was checked by breaking the code on purpose.
- To keep logs longer, for example while building a dataset, set `LOG_RETENTION_DAYS` in `.env` and run `task up` again. Days already dropped do not come back.

## Alternatives considered

- **A separate job** (a Compose container that loops, later a Kubernetes CronJob): one more container and its RAM. It would also have to coordinate with the ingestor, which remembers which days exist and would fail on a day dropped behind its back.
- **`DELETE` of old rows:** slower, and it does not give disk space back. The freed space needs `VACUUM`, or `VACUUM FULL`, which locks the table while it rewrites it.
- **`DETACH PARTITION … CONCURRENTLY`, then `DROP`:** never blocks readers, but it cannot run inside a transaction, and if it is interrupted it leaves a half-detached partition to finish by hand. A short `lock_timeout` gives most of the benefit at this scale.
- **pg_partman** (a Postgres extension that creates and drops partitions): it is not in the `postgres:17-alpine` image, so it would need a custom image. The ingestor already does the creating, and dropping is about 40 lines.
- **Keep fewer days (1 to 3):** less disk, but the Phase 5 baseline and the dashboard's search want a week of history at hand.
