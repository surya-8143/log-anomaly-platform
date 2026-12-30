# 37. The detector service: one reader of every partition, the slowest partition's clock, and an outbox

- **Status:** Accepted (the clock's end-of-partition rule is replaced by ADR 0039's progress markers; since ADR 0109 it asks itself where to read on)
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
- **Progress markers say how far each partition is** (_amended by ADR 0039_). After each batch, log-ingestor puts one in every partition, behind that batch's lines. Before, Kafka's end-of-partition event (`enable.partition.eof`) made a partition "caught up" in the core.

### The clock (`detect.py`)

- **Each source's time is the later of its latest line and its latest progress marker** (_amended by ADR 0039_; it was its latest line). The detector's time is that of the source furthest behind, so a source read ahead closes nothing early.
- **A silent source still moves on, through its markers.** Otherwise the empty partition of a crashed service would stop every verdict, and its silent minutes are exactly what must be scored. _Before ADR 0039,_ a partition read to its end did not hold the clock back until its next line, and when every partition was read to its end, the time was the latest line of all. That let the partition read first run the clock ahead when minutes of lines came at once.
- **Nothing is judged until every source has been heard from**, by a line or a marker, and a line has come. Lines that come before then wait, so the first window is the one after the earliest of them, whichever partition gave it.
- **The watermark never goes back.** No source's time does either: a line or a marker behind it leaves it where it was.
- **One source is the default,** so replays and the parity tests work as before (ADR 0035).

### Each batch

1. **Judge:** the batch's lines and progress markers go to the core.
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
- **A message that breaks its contract** (a line's, or a progress marker's) is counted (`detector_invalid_messages_total`) and skipped, so it cannot block the partition.

### Running it

- **Compose profile `detector`** (`task up PROFILES=shop,pipeline,detector`): first `detector-migrate`, then `detector`.
- **The model folders are mounted read-only** until task 5.4 (c) loads the registry's `champion`.
- **Metrics on port 8130.** How far behind real time the verdicts are is `time() - detector_watermark_timestamp_seconds`.
- **256 MB of memory:** it uses about 110 MB with the models loaded, and a whole day of the shop's real lines added 0.3 MB.
- **Its own log lines are not collected**, so it never judges itself.

## Consequences

- **Reading three partitions at their own speeds gives the same verdicts as reading the lines in time order.** The core's tests write made-up traffic into 3 sources in random batches, each followed by its markers, while reading them in random turns. The end-to-end tests (Redpanda and Postgres in Testcontainers) cover a backlog, lines arriving while it runs, and a restart. Each requires exactly the core's scores and anomaly IDs.
- **A restart costs about two minutes of verdicts:** the minute and the traces still open when it stopped, and the warm-up minute after it starts.
- **A blind spot, closed by ADR 0039:** a partition read to its end because its service is silent looked the same as one whose lines were still on their way. When minutes of lines came at once to a detector that had read every partition to its end, the partition read first ran the clock ahead. The others' lines came too late (182 in a test), and their services looked silent. The progress markers tell the two apart.
- **An anomaly can reach the topic twice** (a crash after sending, before marking). Readers already drop repeats by ID.
- **One process does all the work.** The core handles thousands of lines a second (about 5,500 on the real baseline, through 3 sources); the shop writes about 4.

## Alternatives considered

- **Share the partitions among copies in a consumer group:** a copy holding one partition would see the other services as silent in every minute.
- **One clock for every partition** (the core as it was): a partition read ahead closes minutes early; in the end-to-end test, normal minutes alerted.
- **The wall clock for caught-up partitions:** it would not remove the blind spot, because nothing in `logs.parsed` told a silent service from a late one (until ADR 0039). It would also make replays depend on when they run.
- **Store, send, mark as read, with no outbox** (ADR 0036's plan): an anomaly stored just before a crash would never be sent.
- **Kafka transactions (exactly once):** the database write would still be outside the transaction. The outbox with stable IDs gives at least once, and repeats are harmless.
- **Commit only the offsets below every open window,** so a restart reads the open minutes again and loses nothing: the traces already judged and the minutes already closed would then have to be remembered across restarts too, or a restart would judge part of a trace as a whole one. Two minutes per restart is the cheaper price.
