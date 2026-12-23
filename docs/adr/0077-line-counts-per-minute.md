# 77. Lines counted per minute, and an index of error lines

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

The API's load test ([ADR 0076](0076-api-latency-test.md)) found three slow routes at 10 requests a second: an incident's page (p95 1,862 ms), `templates` (1,016 ms) and the rare-word search (482 ms). From 50 a second on, every route waited 8 to 13 s behind them.

`EXPLAIN (ANALYZE, BUFFERS)` on a database filled as the load test fills it (946,736 lines, all in one day's partition) showed why:

- **`templates`** counts each template's lines over the last day on every request. That is 11 index scans over 946,736 lines: 831 ms. 371 ms of that is Postgres's JIT compiler, which the planner turns on because the query looks expensive. Without JIT it still takes 118 ms, and that grows with the day's traffic.
- **An incident's page** runs two queries that read the whole day's partition, in parallel:
  - its most common templates, which counts the 666,000 lines of its 10 minutes by template: 451 ms;
  - its error lines: 400 ms to find none, because the flood has no error lines.
- **The rare-word search** takes 49 ms alone. It was slow only while it waited behind the other two.

Both counts grow with the number of lines. The shop at its busy rate writes about 864,000 lines a day, and the pipeline keeps up with about 2,000 lines a second ([ADR 0074](0074-load-tests.md)). An index can make each line cheaper to count, but it cannot make the lines fewer. And the answers must not change.

## Decision

**Count lines as they are stored, per minute.** log-ingestor keeps `log_counts`: how many lines each UTC minute has, by service and template (migration 0003).

- **What it counts.** `save_batch` takes the rows the insert really stored (`RETURNING`), so a line read twice counts once. It adds them to their minutes in the same transaction as the lines. Readers see a line and its count together, or neither.
- **Retention.** `drop_day` deletes a day's minutes in the transaction that drops its partition.
- **Counting the past.** At each start, under the writer lock, `check_counts` compares the number of stored lines with the counts' total. If they differ, it counts every line again, in one transaction.
  - They differ at the first start after the migration, since the table starts empty.
  - They also differ after an older ingestor, which does not count, stored lines: for example after the image was rolled back without undoing the migration.
  - The migration itself cannot count them. In Compose it runs while the older ingestor is still writing.
  - The check costs one count of the stored lines per start. On the laptop's everyday database (510,515 lines over 5 days) that took 445 ms cold and 55 ms warm. Counting every line again took 1.1 s, for 23,889 rows of counts.

**Read whole minutes from the counts, the edges from the lines.** platform-api's `counting.lines_by_template(since, until)` splits a span:

- its whole minutes are summed from `log_counts`;
- the parts outside them, under a minute at each end, are counted from `log_events`.

So the answer is exactly the lines' count. `templates` and an incident's most common templates both use it. An incident's span includes its last end, so it is `[start, last end + 1 µs)`: times are to the microsecond, in Postgres and in Python.

**Index only the error lines.** `ix_log_events_errors` is a partial index on `log_events (service, time) WHERE severity IN ('error', 'fatal')`, on every partition. It holds a few lines, so it costs almost nothing to keep up. An incident's error lines come from it.

- Postgres uses a partial index only when it can prove the query asks for no other rows.
- So `incidents.error_lines` writes the severities into the SQL as constants (`literal_execute`).
- With bound values, a plan made for those values would see them, but a generic plan of a statement prepared again and again would not.

**Tests:**

- log-ingestor: the counts equal `log_events` counted by minute after every kind of write: a batch read again, half old and half new, chunks, a dropped day, a late line for a dropped day, a recount, and a restart after an older ingestor's lines. The migration test requires the partial index on a partition made later.
- platform-api (`test_counting.py`): 78 spans whose ends fall on a minute, a microsecond either side of one and inside one, with and without filters. Each must give exactly the count of `log_events`' lines. Two more tests check the plans:
  - a span of whole minutes reads no line at all;
  - the error lines come from the partial index, written with constants.

## Consequences

- **The second run (2026-12-23, [results](../results/performance.md)):** the same flood, 946,336 lines stored.
  - Each route's p95 at 10 requests a second, before and after:

    | Route            |      Before |       After |
    | ---------------- | ----------: | ----------: |
    | `incident`       |    1,862 ms |       34 ms |
    | `templates`      |    1,016 ms |       15 ms |
    | `logs_rare_word` |      482 ms |       98 ms |
    | the other 9      | 30 to 76 ms | 10 to 25 ms |

  - The API is now fast enough up to 50 requests a second; before, it was not at any rate. k6 could start at most 86 requests a second, against 32 before.
  - platform-db used 53 % of one core at 50 a second, where it used about 600 % at 25 before.
  - At 100 a second, platform-api itself used about one core (129 %) and every route waited 2.6 s. The limit is now the API's one process, not the database.
  - Ingestion did not change: log-ingestor kept up to 2,000 lines a second (3,101 at most, against 2,931), and the detector to 4,000.
  - The rare-word search, which this ADR did not change, is now 98 ms: it no longer waits behind the slow queries.
- **What they cost.** Each batch writes one more row per minute, service and template it holds. The table has one row per (minute, service, template) with lines: 195 rows for the flood's 946,736 lines, 15 a minute. The error index holds only the error lines.
- **One more rule.** A new writer of `log_events` must count what it stores, as `save_batch` does. Otherwise the next start sees that the totals differ and counts everything again. Deleting lines by hand has the same effect.
- **Edges cost lines.** A span that does not start or end on a whole minute counts its edges line by line: at most two minutes of lines. The dashboard's default spans end on a minute.

## Alternatives considered

- **Turn JIT off for the API's role:** a one-line fix that brings `templates` from 831 to 118 ms, but the count still grows with the day's lines, and the incident's queries do not use JIT.
- **A covering index `(service, time, template_id)`:** the incident's count would read the index alone, but still one entry per line, 666,000 here. And every line would pay for one more index entry.
- **A materialized view, refreshed on a timer:** its counts would be minutes old, so the answers would change. A refresh also reads every line again.
- **A flag set once the past was counted:** cheaper at start, but a rolled-back ingestor's lines would never be counted. The totals check notices them.
- **Counts in the API, in memory:** the API does not read every line, and each of its processes would need the whole history.
