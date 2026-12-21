# 35. The detector's core: whole minutes and finished traces, in the lines' own time

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

Task 5.4 runs the two models of task 5.3 live, on the parsed lines in `logs.parsed`:

- the **trace model** (ADR 0034): the known patterns of normal requests;
- the **window model** (ADR 0033): PCA residual per service-minute.

Both were trained on what `logad export` makes of the stored lines (ADR 0032): its keys, its minute rows and its traces. Their thresholds hold only for data built the same way. If the live detector builds a key, a row or a trace even slightly differently, the scores are no longer the ones the thresholds were set for, and nothing fails to say so.

The lines arrive through Kafka:

- **At least once.** A line can come twice, with the same `event_id` (ADR 0026).
- **In order per service only.** `logs.parsed` has 3 partitions, keyed by service, so lines of different services can come in a different order than they were written.
- **Sometimes as a backlog,** after the detector or the pipeline was stopped.

The plan said "a sliding window per service (emitted even when empty)". Services use ONNX Runtime only (CLAUDE.md): `logad` brings polars, scikit-learn, pandera and the MLflow client, so the detector cannot import it. The shop writes about 258 lines a minute (the baseline's median).

This ADR covers the core: lines in, verdicts out, with no Kafka, database or network. Reading Kafka, storing anomalies and loading `champion` from MLflow come next (task 5.4, part 2), around it.

## Decision

**A small streaming core in `services/detector` that rebuilds the export's keys, rows and traces line by line, in the lines' own time, with whole-minute windows.** It does not import `logad`; parity tests do, and require the same verdicts.

### Keys and rows, built as `logad` builds them

- **The key** (`lines.py`) is `service | level | template`, plus `method route status` for a request, with `-` for a missing part, as `with_keys` builds it.
- **Attributes are read as the export's SQL reads them.** A method or route must be text, and a status code or duration a JSON number (`true` is not one). A status code with a fraction is rounded half away from zero, as Postgres rounds `numeric`.
- **The row** (`windows.py`) has the columns `feature_matrix` builds, in the order `windows.json` lists them. The median and 95th percentile use polars' arithmetic. NumPy's gives the same values but can differ in the last bit.

### Whole minutes, not sliding windows

A window is a whole minute, `[k × 60 s, (k + 1) × 60 s)` UTC, as polars' `dt.truncate` cuts them. This replaces the plan's sliding window.

The threshold was set on whole minutes. Windows of the same length that start 10 to 50 s past the minute look different to the model. This was measured by scoring them with the deployed models over the baseline's held-out part (351 minutes, about 6 h; probe not kept in the repo):

| Window start, past the minute | Windows at or above the threshold (3 services) | Highest score / threshold |
| ----------------------------- | ---------------------------------------------- | ------------------------- |
| 0 s (as trained)              | 0                                              | 1.00                      |
| 10 s                          | 1                                              | 1.02                      |
| 20 s                          | 6                                              | 1.62                      |
| 30 s                          | 6                                              | 1.94                      |
| 40 s                          | 4                                              | 1.96                      |
| 50 s                          | 3                                              | 1.10                      |

A window every 10 s would raise those 20 false alarms in 6 normal hours, about 3 an hour.

### Time is the lines' own

The detector keeps the latest line time it has seen. The **watermark** is that time minus the **lateness**, 15 s:

- A window closes once the watermark reaches its end.
- A line that comes after its window closed is counted (`late_lines`) and left out of it. That count shows whether 15 s is enough.

So a backlog lands in the minutes its lines were written, and replaying an export gives what `logad` computed from it in one go. No machine's clock plays a part.

### Which windows are scored

- **When any service wrote in a window, every service the model knows is scored,** a silent one too: a crashed service writes nothing.
- **A window in which no service wrote anything is not scored.** Then the pipeline was not running, which says nothing about the shop, and the export leaves such windows out too.

### Traces

- **A trace is finished** once the watermark is 5 s (`trace_idle`) past its last line. The shop's longest deadline is 2 s (ADR 0015), and the longest trace lasted 2.3 s in the baseline and 2.9 s in the dev set.
- **A finished trace is judged:** its lines are sorted by time, service and event ID (as `build_traces` sorts them), and its pattern, the keys sorted, is looked up.
- **A line that comes after its trace was judged** is counted (`late_trace_lines`) and dropped. The trace's ID is remembered for 10 min, so the line does not start a new trace.

### What is not judged

- **The first window after the detector starts is a warm-up,** and so is every trace with a line in it. The detector may start mid-minute, and a window holding only part of its lines would alert after every restart. Training left out such cut-short minutes too (`next_to_gap`).
- **A line seen twice counts once:** it is dropped by `event_id` while its window and trace are open.

### Loading and swapping models

- **Loading checks every file against its manifest:** the ONNX file's sha256, the feature order the detector builds, and the service, features and window length the ONNX file carries in its own metadata. A wrong or mismatched file fails at load time rather than scoring silently.
- **A new champion is swapped in** and judges whatever closes after that.
- **A window model trained on another window length** raises `WindowLengthChangedError`, because the open windows would be wrong. The service then starts again (crash-only, part 2).

### Tests: `logad` is the reference

`tests/test_parity.py` gives the same lines to the detector and to `logad`. It requires the same windows, scores (ONNX Runtime on `feature_matrix` rows), alerts, traces and anomalies:

- **Made-up shop traffic** with faults (failed checkouts, a silent service, slow requests, a new route), through models trained by `logad`'s own training code.
- **The real dev set** of 2026-12-16, through the real models, when the DVC outputs are on the machine (CI skips it). All 7,352 lines give the export's keys. The 78 windows scored are the export's from the second minute on. The 62 alerting traces are the same as in task 5.3.
- **The export's SQL:** odd attributes stored in Postgres by log-ingestor's own code, read back with `read_platform_db`, and compared with the detector's reading of the same attributes.

22 bugs planted one at a time (rounding, warm-up, lateness, duplicates, trace order, silent minutes, threshold, ...) all made a test fail. The core handles about 11,000 lines a second on the laptop.

## Consequences

- **A replay gives the training code's answer.** A disagreement between the live detector and an export is a bug, and the parity tests find where.
- **The core is tested without Kafka, a database or the network.**
- **Alerts wait for the window to close:** up to 75 s after a minute's first line (the minute, then the lateness). A trace waits 20 s after its last line. Task 5.6 measures the time to detect.
- **After every restart, the first minute is not judged.**
- **If every service goes quiet at once, no window closes,** because the watermark only moves when lines come. That looks like a stopped pipeline, which the window model does not judge either way. Part 2's metrics should show when no line has come for a while.
- **Templates are taken from the message,** as the parser named them when the line came. The export takes the template's current text from `log_templates`. When Drain3 later makes a template more general, its lines get a new key, which counts as unseen until the models are trained again.
- **Memory stays small:** open windows (a minute and 15 s of keys), traces open for a few seconds, and 10 min of judged trace IDs.
- **Two copies of the key and row rules** (`logad` and the detector) must be kept in step. A change to one fails the parity tests until the other follows.

## Alternatives considered

- **Sliding windows (60 s, every 10 s):** about 3 false alarms an hour on normal data (table above), and the threshold would need setting again on windows the export does not build.
- **Wall-clock windows (when a line is read, not written):** a backlog after a restart would land in the wrong minutes, and a replay would not match the export.
- **Import `logad` in the detector:** polars, scikit-learn, pandera and the MLflow client in a service image, against the onnxruntime-only rule. About 200 lines are written again instead, and the parity tests keep them equal.
- **A stream-processing framework** (Bytewax, Faust): windows and watermarks built in, but another dependency to learn and run for a few hundred lines a minute. Its window rules would still have to match `logad`'s exactly.
- **End a trace at its storefront `request completed` line:** a crashed service never writes it. An idle time covers every case.
