# 39. Progress markers in logs.parsed: log-ingestor says how far every partition is

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

The detector's clock (ADR 0037) follows the partition of `logs.parsed` furthest behind. A partition read to its end (Kafka's end-of-partition event) stops holding the clock back until its next line arrives. Without that rule, the empty partition of a silent service would stop every verdict.

While building task 5.4 (c), a test sent seven minutes of lines at once to a detector that had read every partition to its end, as happens when the pipeline flushes a backlog after an outage. 182 lines came too late for their minutes, and their services looked silent: false alarms.

- **The cause:** one partition's lines were fetched first. The others still counted as caught up, so that one partition moved the clock seven minutes ahead before the other partitions' lines were read.
- **A detector-only fix was tried and was not enough.** librdkafka's cached high watermarks show a partition with lines fetched but not read yet, and treating such a partition as behind fixed most runs. But in about one run in six, the first partition's lines were read before the others' lines had even reached Redpanda. Kafka cannot tell "this partition is silent" from "its lines are a few milliseconds behind".
- **Only the writer knows.** log-ingestor writes every partition of `logs.parsed`, in the order it reads `logs.raw`. It knows how far it has got, whichever partitions its lines went to.

## Decision

**After each batch's lines, log-ingestor sends a progress marker to every partition of `logs.parsed`: "every line read so far is sent, the latest written at `latest`". Kafka keeps a partition's order, so a reader that reaches a marker has every line of that partition sent before it.**

- **The marker** keeps its own contract, `contracts/logs.parsed.progress.schema.json` (`IngestProgress`): one field, `latest`. It carries the Kafka header `kind: progress`. A log line has no `kind` header, so readers that came before the markers see every message without one as a line. The helpers are in `py_common.progress`.
- **When:** after every batch with lines, to every partition (asked once at start: a partition added later needs a restart). It goes in the same flush as the lines, after them; the producer is idempotent, so a retry never puts a marker before its lines.
- **`latest` never goes back.** It is the latest line time log-ingestor has read since it started; a batch of older lines repeats it. After a restart it starts again from the first batch, and a reader keeps the highest it has seen.
- **What it promises:** every line read so far is sent. Lines that log-ingestor reads later can still be a little older than `latest`, because lines can be out of order before it (the Collector reads each container's file separately). Readers keep their lateness for that (the detector: 15 s).

**What the detector does with them** (`Detector.progress`, ADR 0037 amended):

- **Each partition's time is the later of its latest line and its latest marker.** The clock is still the partition furthest behind, and the end-of-partition rule is gone (`enable.partition.eof` is off).
- **A silent partition gets markers,** so it does not hold the clock back for long.
- **A partition whose lines are still on their way holds the clock** until it is read past them, because its marker comes after them.
- **Markers are counted** (`detector_progress_markers_total`). One that breaks its contract is counted as invalid and skipped, as a broken line is.

## Consequences

- **The race is gone, not just narrowed:** the order inside a partition does the work, not timing.
  - The end-to-end test that sends seven minutes of lines at once to a detector that has read every partition to its end passed 25 runs out of 25. The cached-high-watermark attempt failed about one run in six.
  - The core's tests write made-up traffic into 3 sources in random batches, each with its markers, while reading them in random turns, and require the verdicts of one source read in order. With a clock that follows the source furthest ahead instead, all 8 seeds fail.
- **A few more messages:** one marker per partition per batch (3 per batch in Compose), about 40 bytes each.
- **Readers of `logs.parsed` must tell markers from lines.** The detector is the only one (ADR 0027), and `py_common.progress.is_progress` is the test. Every test helper that reads the topic sees the header (`Sent.is_progress`).
- **The detector needs log-ingestor's markers.** With a log-ingestor from before them, a partition with no lines is never heard from, and nothing is judged. `task up` builds both from the same commit (`--build`), so they change together.
- **When log-ingestor stops, the markers stop**, and so does the detector's clock: it cannot judge minutes it has no lines for. A minute with no line at all is not scored anyway (ADR 0035).
- **log-ingestor now needs `logs.parsed` at start** to know its partitions, and stops with exit code 1 if it is missing (as the detector does). Its producer has `allow.auto.create.topics` off: librdkafka's default would create a missing topic just by asking for it, on a broker that allows that (the test Redpanda does), and topics are made only by `create-topics.sh` (ADR 0023).

## Alternatives considered

- **Cached high watermarks in the detector** (tried; ADR 0037's rule plus "a partition with lines fetched and not read is behind"): it fails whenever one partition's lines reach Kafka before the others'.
- **A brake on the clock** (it may pass a caught-up partition by at most some seconds of line time per second of real time): it closes the race in practice, but it is a heuristic tied to the wall clock. And catching up after a long restart would be slow while any partition is silent.
- **A separate topic for progress:** its messages are not ordered with the lines. Each marker would have to name the offsets it covers in every partition, and the reader would have to wait for both.
- **Progress in every line's message:** a silent partition gets no lines, so it would never move.
- **A union in the `logs.parsed` schema** (line or marker): every reader's generated type would change for a message most of them skip. A header and a second schema keep `ParsedLogEvent` as it was.
