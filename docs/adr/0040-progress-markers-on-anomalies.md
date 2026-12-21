# 40. Progress markers on anomalies: the detector says how far its verdicts are

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

The incident correlator (task 5.5) groups anomalies into incidents. It reads only the `anomalies` topic, and it must resolve an incident once things have been normal for 3 minutes (the plan's "3 normal windows").

The topic carries alerts and nothing else. ADR 0036 kept the normal minutes' scores off it: 3 messages a minute, nearly all of them normal. So when the topic is quiet, the correlator cannot tell three things apart:

- the minutes were judged and were normal;
- the detector is behind, with a backlog to read, and its alerts are still to come;
- the detector is down.

Only the first one may resolve an incident. log-ingestor had the same problem one hop earlier: a silent partition looked the same as one whose lines were on their way (ADR 0039).

On 2026-12-21 the user chose progress markers from the detector over two other ways (see the alternatives).

## Decision

**After a batch whose judged time entered a new window (a minute), the detector sends a progress marker to `anomalies`: "every verdict about lines up to `judged_until` is made, and its anomalies were sent before this marker".**

- **The marker** has its own contract, `contracts/anomalies.progress.schema.json` (`DetectorProgress`), with one field: `judged_until`. It carries the Kafka header `kind: progress`, as log-ingestor's markers do (ADR 0039, `py_common.progress`), and no key.
- **What `judged_until` is** (`Detector.judged_until`): the earlier of two times.
  - **Windows:** every window ending at or before it is closed.
  - **Traces:** every trace whose last line is at or before it is judged. That is the watermark less the 5 s a trace waits (ADR 0035).
  - A trace can still be judged after its minute's window has closed, so the windows alone would promise too much.
- **When:** in the batch loop, after the batch's anomalies are stored, sent and confirmed, and before the batch is marked as read. The topic has one partition, so every anomaly the marker covers is ahead of it. A marker the topic refuses stops the detector (crash-only), and the batch is read again.
- **How often:** once a minute while lines stream in. When the detector reads a backlog, judged time jumps several minutes in one batch, and that batch sends a single marker.
- **It never goes back while the detector runs.** After a restart, the first marker can be a little behind the last one sent before: the minute that was open is lost (ADR 0037). Readers keep the latest.

**What a reader may conclude:** a time up to `judged_until` with no anomaly was judged normal, or was not judged at all. A minute is not judged when it is a warm-up after a start, or when nobody wrote a line in it (ADR 0035). A whole minute with no line at all means the pipeline was not running, which says nothing about the shop.

## Consequences

- **The correlator can resolve incidents in the lines' own time.** A detector reading a backlog sends no marker past the alerts still to come, so an incident never resolves early. A replay gives the same incidents as the live run.
- **A stopped detector stops the markers,** so its open incidents stay open: nobody can say the problem is over. The same holds when log-ingestor stops, because the detector's clock stops with it (ADR 0039).
- **Readers of `anomalies` must tell markers from anomalies** by the header. The test helper `Surroundings.sent()` skips them, and `Surroundings.markers()` checks what they promise.
- **The tests:**
  - **Core:** a property test checks that no verdict ending at or before `judged_until` comes after it, on one source and on three sources written and read in random turns. With `judged_until` set to the closed windows alone, 5 of those tests fail.
  - **Runner:** the marker's place in each batch and its times are checked, and so is the failure when the topic refuses it.
  - **End to end:** with Redpanda, no anomaly ending at or before a marker's time comes after that marker, and streamed lines give one marker per minute.

## Alternatives considered

- **Read `detector.window_scores` in platform-db** for the normal minutes: no detector change. But one service would read another's tables (ADR 0030: each owns its schema), and the correlator would no longer be driven by Kafka alone. Tests would need the detector's database, and a replay of the topic would not be enough.
- **The wall clock** (resolve after 3 minutes of real time with no anomaly): the simplest. But when the detector falls behind, incidents resolve while their alerts are still to come, then open again. A replay would also depend on when it runs.
- **Every window score on the topic,** normal ones too: rejected by ADR 0036. It is 3 messages a minute, and a reader would still need to know which minutes were never judged.
- **A marker after every batch:** batches come several times a second. The correlator needs minutes, not milliseconds.
- **The watermark as the marker's time:** a trace is judged 5 s after its last line, so an anomalous trace could come after a marker that had passed its end.
- **A separate topic for the markers:** Kafka keeps no order between two topics. Each marker would have to name the offset it covers, and the reader would have to wait for both topics.
