# 37. The detector service: one reader of every partition, the slowest partition's clock, and an outbox

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

The detector's core (ADR 0035) judges lines in their own time, and ADR 0036 says where its verdicts go: one `anomalies` message per alert, and rows in platform-db. What is left is the service around them: reading `logs.parsed` from Kafka, and writing the verdicts without losing any.

Three things shape it:

- **`logs.parsed` has 3 partitions, keyed by service** (ADR 0023, 0026), and a consumer reads them at their own speeds. After a restart with a backlog, librdkafka fetches up to 1 MB from a partition at a time: about 2,500 lines, half an hour of one service. The core's clock was simply the latest line, so a partition read ahead would close minutes before the other partitions' lines arrived. Their services would look silent and their lines would come too late. In the end-to-end test, one clock for all three partitions turned normal minutes into alerts, scored as if a service had gone silent.
- **A verdict needs every service's lines.** A minute is scored for every service, a silent one too, and a request crosses services. The work cannot be split by partition among several copies.
- **Crash-only, as log-ingestor** (ADR 0026): on any error the process stops and Compose starts it again. ADR 0036 planned "store, then send, then mark as read", but that order can lose an anomaly. If the detector crashes after storing an anomaly and before the topic confirms it, the restart does not make it again: the lines after the restart start with a warm-up minute (ADR 0035), and the lines before it were already marked as read.

## Decision

**One detector reads every partition. Each partition is a source with its own time in the core, and the detector's clock is the source furthest behind. The anomalies table is also an outbox: an anomaly is stored first, then sent, then marked as sent.**

### Reading Kafka

- **Every partition is assigned to the one detector by hand** (`assign`), rather than shared through Kafka's group protocol. The group ID (`detector`) only keeps the offsets.
- **One copy at a time:** the detector holds a Postgres advisory lock, as log-ingestor does. A second copy waits for the first to stop.
- **A group with no offsets starts at the newest lines** (`START_FROM=latest`), so a first start does not judge a day of old lines. The tests start at the oldest (`earliest`).
- **Kafka tells it when a partition is read to its end** (`enable.partition.eof`). That event is what makes a partition "caught up" in the core.

### The clock (`detect.py`)

- **Each source's time is its latest line.** The detector's time is that of the source furthest behind, among those still being read, so a source read ahead closes nothing early.
- **A caught-up source does not hold the clock back** until its next line. Otherwise the empty partition of a crashed service would stop every verdict, and its silent minutes are exactly what must be scored. When every source is caught up, the time is the latest line of all.
- **Nothing is judged until every source has been heard from**, by a line or by being caught up. Lines that come before then wait, so the first window is the one after the earliest of them, whichever partition gave it.
- **The watermark never goes back.** A caught-up source that gets a line behind the others makes the "furthest behind" time drop, but the watermark keeps its old value.
- **One source is the default,** so replays and the parity tests work as before (ADR 0035).

### Each batch

1. **Judge:** the batch's lines, and its end-of-partition events, go to the core.
2. **Store** the scored windows and the anomalies in one transaction. A new anomaly has no `published_at` yet.
3. **Send** every anomaly not sent yet to `anomalies`, wait until the topic has confirmed all of them, and set their `published_at`.
4. **Mark the batch's lines as read** (commit the offsets).

**At start, before reading,** it sends the anomalies a crash left unsent. Migration 0002 adds `published_at` and a partial index on the unsent rows, so finding them stays cheap however many are stored.

| A crash between… | What happens next                                                                                                                               |
| ---------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| 2 and 3          | The stored anomalies are sent at the next start.                                                                                                |
| 3 and 4          | They may be sent twice, and readers drop repeats by `anomaly_id` (ADR 0036). The lines are read again; each verdict they repeat is stored once. |

### Failures

- **Any database or Kafka error stops it** (crash-only), and Compose starts it again.
- **A missing topic** stops it at once, with a line naming the topic.
- **Models that do not load** stop it at once too: their files are checked against the manifests (ADR 0035).
- **A message that breaks the `logs.parsed` contract** is counted (`detector_invalid_messages_total`) and skipped, so it cannot block the partition.

### Running it

- **Compose profile `detector`** (`task up PROFILES=shop,pipeline,detector`): first `detector-migrate`, then `detector`.
- **The model folders are mounted read-only** until task 5.4 (c) loads the registry's `champion`.
- **Metrics on port 8130.** How far behind real time the verdicts are is `time() - detector_watermark_timestamp_seconds`.
- **256 MB of memory:** it uses about 110 MB with the models loaded, and a whole day of the shop's real lines added 0.3 MB.
- **Its own log lines are not collected**, so it never judges itself.

## Consequences

- **Reading three partitions at their own speeds gives the same verdicts as reading the lines in time order.** The core's tests read made-up traffic through 3 sources in random turns. The end-to-end tests (Redpanda and Postgres in Testcontainers) cover a backlog, lines arriving while it runs, and a restart. Each requires exactly the core's scores and anomaly IDs.
- **A restart costs about two minutes of verdicts:** the minute and the traces still open when it stopped, and the warm-up minute after it starts.
- **A blind spot:** a partition that is caught up because its service is silent looks the same as one whose lines log-ingestor has not passed on yet.
  - If log-ingestor falls far behind and catches up one service's backlog before another's, the detector can raise silent-service alerts and count the other service's lines as late.
  - log-ingestor's own restarts take a few seconds, well within the 15 s lateness.
- **An anomaly can reach the topic twice** (a crash after sending, before marking). Readers already drop repeats by ID.
- **One process does all the work.** The core handles thousands of lines a second (about 5,500 on the real baseline, through 3 sources); the shop writes about 4.

## Alternatives considered

- **Share the partitions among copies in a consumer group:** a copy holding one partition would see the other services as silent in every minute.
- **One clock for every partition** (the core as it was): a partition read ahead closes minutes early; in the end-to-end test, normal minutes alerted.
- **The wall clock for caught-up partitions:** it would not remove the blind spot, because nothing in `logs.parsed` tells a silent service from a late one. It would also make replays depend on when they run.
- **Store, send, mark as read, with no outbox** (ADR 0036's plan): an anomaly stored just before a crash would never be sent.
- **Kafka transactions (exactly once):** the database write would still be outside the transaction. The outbox with stable IDs gives at least once, and repeats are harmless.
- **Commit only the offsets below every open window,** so a restart reads the open minutes again and loses nothing: the traces already judged and the minutes already closed would then have to be remembered across restarts too, or a restart would judge part of a trace as a whole one. Two minutes per restart is the cheaper price.
