# 75. The detector finds what became final in queues, not by looking at everything

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

The first load test ([ADR 0074](0074-load-tests.md)) found the detector keeping up only to 125 lines a second, and reading _fewer_ lines the higher the rate: 149 a second at 250, 42 at 4,000, with one core busy throughout.

A profile confirmed the cause. The run used cProfile, with the recorded busy minute made denser to 250 lines a second over 3 minutes of the lines' own time:

- `Detector._advance` took 62.0 of 65.5 seconds.
- The rest of the work, which is making keys, window rows, and model lookups, took under 3 seconds.
- Throughput fell from 10,974 to 415 lines a second as the run went on.

After _each_ line, `_advance` looked at every open trace to see whether it had been idle for `trace_idle`. It then looked at every remembered trace ID (judged or skipped, kept for `remember_traces`, 10 minutes) to see whether it could be forgotten. The busy minute has about 1.7 lines a trace. At 250 lines a second that is about 150 new traces a second, so about 90,000 remembered IDs, all looked at for every line. Each line cost more as the traffic grew, and a backlog of dense traffic was read ever more slowly.

The fix must not change a single verdict. These tests pin them down:

- the parity tests compare the verdicts with `logad`'s ([ADR 0035](0035-detector-core.md));
- the behaviour tests replay recorded campaign minutes ([ADR 0044](0044-model-behaviour-tests.md));
- `judged_until` has a meaning that must hold ([ADR 0040](0040-progress-markers-on-anomalies.md));
- the memory tests require what is held to stay flat.

## Decision

The detector keeps three queues (heaps of `(time, trace ID)`):

- `_due`: the open traces, each by its last line plus `trace_idle`;
- `_judged_queue`: the judged traces' IDs, each by its last line;
- `_skipped_queue`: the skipped traces' IDs, each by the last of their lines seen.

`_advance` takes from each queue only the entries whose time the watermark has passed. That costs O(log n) per entry instead of a look at every trace per line.

**One entry per trace, at or before its real time.**

- An entry is queued when its trace opens, is judged or is skipped.
- A trace's last line can move later after that, so an entry may come up early. It is then checked against the trace as it is now, which is still in the dicts. If the trace is not due yet, it is queued again at its real time.
- Traces dropped in the warm-up leave a stale entry. That entry comes up before the ID can be forgotten, because `remember_traces` must cover `trace_idle` (a check the settings already make). So an ID never has two entries, and `_forget` can count on the one it finds.
- Finished traces still come out sorted by their first line and ID, as before.

**The old scan is the reference.**

- `tests/test_queues.py` keeps the old `_advance` as `ScanningDetector`.
- A Hypothesis test (400 examples) gives both detectors the same lines and markers and requires the same findings from every call, in order, along with the same stats, watermark, `judged_until` and held counts. The input uses two sources, short settings and few trace IDs, so that IDs come back after they are forgotten. It also has late lines, very late ones (into the warm-up), repeats, and jumps in time.
- A test pins the edge random times rarely hit: a skipped ID whose queue entry is early, with the watermark at exactly `remember_traces` after its last line.

`Held` counts the queues' entries (`queued`). `test_buffers.py` requires one entry per open trace and remembered ID in steady traffic, and none once everything is final.

## Consequences

- **The core alone**, on the same denser busy minute as the profile:
  - 3 minutes at 250 lines a second: 45,150 lines in 0.5 s instead of 65.9 s (84,410 lines a second instead of 685). The findings and stats are the same.
  - 12 minutes at 250 lines a second, with about 89,000 IDs remembered: 42,702 lines a second on average. The rate no longer falls as the remembered IDs grow.
- **The pipeline under load** (`task perf`, 2026-12-23, the same plan as ADR 0074's first run, [results](../results/performance.md)):
  - The detector kept up at every step, up to 4,000 lines a second. There it read all that log-ingestor passed on, 3,165 lines a second, at 14 % of one core; before the fix it used a whole core at every step from 250 up.
  - After the last step it caught up in 50 s. Before the fix, 853,420 lines were left after 10 minutes, so the run is now 9 minutes shorter (13.5 minutes).
  - log-ingestor is now the first to fall behind, still at the same step: it kept up to 2,000 lines a second and read 3,143 at 4,000 (1,709 in the first run).
- **Planted bugs:** all 12 planted in the queues were caught, 3 of them by the code looping forever. The first try missed 2, which led to the edge test and the `queued` check.
- **Memory is now the detector's limit, not its CPU.** A detector that fell behind left its backlog in Kafka; one that keeps up holds 10 minutes of trace IDs. Measured on the denser busy minute, a remembered ID takes 231 bytes: 166 for the dicts the old code had too, and 65 for its queue entry.
  - At the load test's top step the detector used 252 of its 256 MB. The steps are 2 minutes each, so its 10 minutes of IDs were partly from slower steps.
  - At a rate held for 10 minutes or more, the IDs need about 83 KB per line a second (the busy minute has 1.66 lines a trace). The detector rests at about 77 MB, so it has room for about 1,800 lines a second. That is an estimate from these numbers, not a measurement, and it is about 180 times busy normal traffic.
  - Above that rate it would swap: the detector sets only `mem_limit`, so Docker allows as much swap again, and the detector slows down. Past that the kernel kills it, and it restarts without its open minute and warm-up minute, as after any restart.
  - The load test's short steps do not show this. A long step at one rate would.
  - At the shop's own rate, all of this is a few hundred kilobytes.
- **What to look after:** a change to when a trace is due or forgotten goes into both `_advance` and `ScanningDetector`, or `test_queues.py` fails.

## Alternatives considered

- **Skip the work while the watermark has not moved:** less work, but a line far behind the watermark can still open a trace that is due at once, so the scans would still be needed. Under load the watermark moves with almost every line anyway.
- **Queues kept in time order (deques) instead of heaps:** traces are judged in nearly, but not exactly, the order of their last lines. A line far behind the watermark is judged at once with an old time, so a deque would forget some IDs late or early, and the verdicts would change.
- **Updating a trace's entry when a later line comes** (a heap with decrease-key, or one entry per line): more work and memory per line than re-queueing an entry when it comes up early, which happens at most once per later line.
- **A shorter `remember_traces`:** less memory, but late lines of judged traces would start new traces again, which changes verdicts. It is a separate decision, if memory ever needs it.
