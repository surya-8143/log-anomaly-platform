# 32. The shop's dataset: keyed lines as per-trace sequences and per-service windows

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

Task 5.3 trains the live models on the shop's own logs, not on HDFS:

- a **sequence model** (the best architecture from HDFS) learns which lines follow which;
- a **window model** (Isolation Forest, one per service) learns what a normal minute of a service looks like.

Each needs its data in a fixed shape. The detector (task 5.4) will build the same shapes live from `logs.parsed`.

What the data is like (platform-db, the chaos checks of 5.1):

- **Templates say little on their own.** The shop's messages are fixed texts with the values in fields (ADR 0014), so Drain finds about 24 templates. `request completed` is one template in every service, at every level: a storefront 200 and an orders 503 look the same. The fields that tell them apart are `method`, `route` (a pattern, like `/cart/:cartId`), `status_code` and `duration_ms`.
- **Traces are the shop's sessions.** HDFS had block IDs; the shop has W3C trace IDs (ADR 0017). k6 sends no `traceparent`, so one request from a shopper is one trace (ADR 0019):
  - a purchase is 10 lines across all three services;
  - most traces are 1 or 2 lines: a page view, or a cart change and its request line.
- **Lines that belong to no trace:** start-up, shutdown and some library lines.
- **The data does not last.** platform-db keeps 7 days (ADR 0028). Training data must be saved to files.
- **The laptop sleeps.** A 12–24 h run will have gaps when nothing ran at all.
- **Faults outlast themselves.** A fault (ADR 0030) is recorded from its request to its healing, but a restarted service logs its start-up and a backlog drains after the fault ends.
- **Volume** (one clean hour, which is one squeezed day): 14,066 lines and 9,059 traces. A minute has from 30 lines (the night) to about 500 (the evening peak). 24 h is about 340,000 lines.

## Decision

`logad export` (task `ml:export-shop`) reads one period from platform-db. It writes five files into `ml/data/processed/shop/<name>/`: `baseline` by default, `campaign-<id>` with `--campaign`. The code is in `ml/src/logad/shop.py`.

| File              | One row per        | Columns                                                                                      |
| ----------------- | ------------------ | -------------------------------------------------------------------------------------------- |
| `events.parquet`  | log line           | time, service, level, template, method, route, status code, duration, trace, key, fault      |
| `traces.parquet`  | trace              | its keys in time order, the services it went through, start, end, length, errors, fault      |
| `windows.parquet` | service and minute | its keys, lines, errors, warnings, requests, 5xx, request duration p50/p95/max, fault        |
| `keys.parquet`    | key                | the vocabulary: what each key is made of, and how many lines had it                          |
| `summary.json`    | export             | the period, the counts, each service's silent windows, the faults and how much they labelled |

### The key

A line's **key** is what the models count and sequence: `service | level | template`. A request line (one with a route) adds `method route status`.

```text
shop-orders | error | request completed | POST /orders 503
shop-orders | info  | order created
```

- Routes are patterns, so the vocabulary stays small: 56 keys in everything stored so far, chaos checks included.
- The status code stays whole, not as a class like `4xx`. A 402 (a declined card) is normal, and a 404 after a bad link is normal; a 400 burst is not.
- A field of the wrong JSON type reads as missing (`-` in the key), never as an error. A bad line must not stop an export.

### Traces and windows

- **Traces:** the lines with a trace ID, grouped by it, keys in time order (ties broken by service, then line ID, so an export is repeatable).
- **Windows:** every service × every minute of the period (`--window`, default 60 s).
  - A minute in which a service wrote nothing is **kept**, as a window with no keys and zero counts. A silent service is what a crash looks like.
  - A minute in which **no** service wrote anything is **left out**: the stack or the laptop was off. The summary counts these as `idle_windows_left_out`.
  - Durations are measured over request lines only. A window without requests has none, not 0.
- **Whole windows only.** The period's start is rounded up and its end down, to a multiple of the window length since 1970. So a partial first or last minute never looks like a quiet one, and two exports of overlapping periods share their windows' edges.
- **The period:** `--since` and `--until` (ISO times; UTC unless they say otherwise), or `--campaign N` (the campaign's own start and end; refused while it runs). By default it is everything stored.

### Fault labels

Every events, traces and windows row has a `fault_id`: the fault whose span overlaps the row.

- **The span:** from the fault's `requested_at` to `--margin` seconds (default 120) after its `ended_at`, or after the period's end if it has not ended.
- **Overlaps:** a window's end is not part of it, so a window ending as a fault starts is not that fault's. When two spans overlap a row, the latest fault wins. Faults run one at a time (ADR 0030), so that is the fault running then, or else the one that ended last: the likelier cause. Campaign gaps (300–600 s) are longer than the margin, so this only happens with faults started by hand.
  - _Changed on 2026-12-21._ The earliest fault won at first. In the dev set, where faults were started by hand less than the margin apart, that gave each fault's failed requests to the fault before it: the four `db_outage` faults' failed checkouts were labelled with the crash, slowdown or leak that had just ended.
- **Every fault row labels, whatever its status.** A `failed` or `aborted` fault may still have changed the shop. The summary lists each fault's scenario and status, so the evaluation (5.6) can decide what counts.
- **The export labels; it does not filter.** Training (5.3) drops labelled rows. The evaluation scores them. One file serves both.
- With no `chaos` schema in platform-db (chaos-controller never ran), nothing is labelled.

### Reading platform-db

- **psycopg, as `logad[platform]`:** a separate extra, so the Kaggle notebook's install (`logad[train]`) does not grow.
- **Plain SQL:** one query for the lines, one for the faults; logad needs no ORM. Times are read in UTC.
- **The database URL** comes from `--database-url`, else `PLATFORM_DATABASE_URL`, else the local stack's. The task builds it from `PLATFORM_DB_PASSWORD` in `.env`. The summary names only `host:port/database`, never the user or the password.
- **Failures:** if platform-db does not answer, or there is nothing to export, the command says so and exits 1. Nothing is written.

### Checks

Each table meets a pandera contract before it is written (`SHOP_*` in `schemas.py`, strict):

- a window's line count equals its number of keys, and its 5xx count is at most its request count;
- one window per service and minute;
- a trace's length equals its number of keys;
- IDs are 32 hex characters.

The tests (`ml/tests/test_shop.py`) check each rule above on lines made in the test. A property test checks that every line lands in exactly one window and at most one trace. The last group reads a real Postgres, migrated by log-ingestor and chaos-controller and filled through log-ingestor's own `Store`; its lines cross midnight, so they span two day partitions. Nine deliberate bugs, one at a time, each failed a test.

## Consequences

- **Training reads files, not a database.** The models of 5.3 can be retrained from an export long after platform-db has dropped those days.
- **The detector must build the same key and windows.** Task 5.4 needs the same key from a `logs.parsed` message. It will either import this code or copy it, with a test that both give the same key for the same lines.
- **A key never seen in training is a signal.** A new status code on a route, or a new template, is out of vocabulary for the sequence model.
- **The edges of a run are not normal.** Services start a few seconds apart, so the first minute can have a silent service. The runbook ([shop-baseline](../runbooks/shop-baseline.md)) leaves a few minutes at each end. Traces cut by the period's edges are partial; there are a handful at most.
- **A service silent for the whole period is not in the windows.** The services are the ones that wrote at least one line. Over a baseline that is all three.
- **A label is coarse.** Every window or trace that overlaps a fault's span is labelled, including a quiet minute at the end of the margin.
- **Exports are snapshots, not tracked yet.** They are gitignored under `ml/data/processed/`. Task 5.3 decides whether DVC tracks the baseline it trains on.

## Alternatives considered

- **The template alone as the key:** 24 keys, but a 503 looks like a 200. The sequence model would see an error only through a separate error line, and the window model could not count 5xx by route.
- **Fixed time windows as the sequences**, as in papers on logs without sessions: the shop has real sessions (traces), and a window mixes unrelated shoppers.
- **Leaving out every window with a silent service:** that would hide the crashes that the window model must flag.
- **Reading `logs.parsed` from Redpanda:** its retention is shorter than platform-db's, and replaying a period needs offsets by time. platform-db holds the same lines, indexed by time and partitioned by day.
- **Windows by `ingested_at`:** ingestion lag would move lines between minutes. `time` is when the shop wrote them.
- **Filtering faults out in the export:** then the evaluation would need a second export. Labels as a column serve both.
- **SQLAlchemy in logad:** another dependency for one read query.
