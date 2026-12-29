# 33. The shop's window model: PCA residual per service, compared with Isolation Forest

- **Status:** Accepted. [ADR 0095](0095-what-the-window-model-must-not-mind.md) changes three things: request times count as varying by at least 5 ms, a silent minute and a line never seen always alert, and the kept components explain 97 % of the variance. The numbers below are those of the first model; today's are in the [results](../results/shop-windows.md).
- **Date:** 2026-12-21

## Context

Task 5.3 (b) trains the **window model**: for each service, what a normal minute looks like. The plan named an Isolation Forest per service. The detector (task 5.4) will score every service-minute live and alert on unusual ones.

The data comes from `logad export` (ADR 0032):

- **The baseline:** 24 h of normal running, 2026-12-16 14:35 to 2026-12-17 14:25 UTC ([results](../results/shop-baseline.md)). It has 1,414 minutes × 3 services and 36 keys. It also holds a 16-minute gap (the laptop slept) and one real incident, an orders-db timeout at 10:42 UTC.
- **The dev set:** the chaos checks of 2026-12-16, 09:47 to 10:49 UTC. 12 faults label windows, in 81 service-minutes. It was exported from platform-db before retention drops that day, and it is the only labelled data until task 5.6's campaign.

A fault shows in a service's minute in one of these ways:

- **lines it never wrote in normal running:** a new error, a new status code on a route, or start-up lines after a restart;
- **slower requests;**
- **fewer lines,** down to none: a crashed service.

Two constraints apply:

- **Services run ONNX Runtime only** (CLAUDE.md). Exporting an Isolation Forest needs `skl2onnx`, a new download. PCA residual is already exported by a graph built by hand (ADR 0010).
- **No labels may set the threshold.** The 12 faults of the dev set are too few to tune on, and 5.6 must evaluate on data that chose nothing.

A first prototype of the plan's model, an Isolation Forest per service, caught 2 of the 9 faults that labelled windows then (see the note below). PCA residual on the same features caught all 9.

## Decision

**Train both models per service on the same minutes, and deploy PCA residual.** One ONNX file per service. Isolation Forest is trained and reported for comparison only. The code is in `ml/src/logad/shop_windows.py`; the task is `ml:train-shop`, and DVC runs it as the stage `shop_windows`.

### Features

A service's minute becomes one row, its columns in this order:

| Columns                                                    | What they hold                                                        |
| ---------------------------------------------------------- | --------------------------------------------------------------------- |
| `key=<key>`, one per key the service wrote in training     | how many of the minute's lines had that key                           |
| `unseen`                                                   | lines with any other key: never written by this service in training   |
| `lines`, `errors`, `warnings`, `requests`, `server_errors` | the window's counts                                                   |
| `duration_p50_ms`, `duration_p95_ms`, `duration_max_ms`    | its requests' durations; 0 when it had no requests (a silent service) |

- **Each column is divided by its spread in training** (`weighting: standard`, `UnitVariance` in `features.py`). Counts and milliseconds are in different units. Without this, request times that vary by hundreds of milliseconds hide changes in the counts. In a test on made-up minutes like that, minutes whose database queries vanish alerted 80 % of the time with the weighting, and 17.5 % without it.
- **A column that never varied keeps weight 1.** `unseen`, `errors` and `server_errors` are always 0 in normal running. Any value they take later is new, and adds its own square to the score: for 5 new error lines, the `unseen` and `errors` columns alone add 25 each.

### Which minutes do what

- **Train:** the first 75 % of the baseline's minutes, 1,058 per service.
- **Held out:** the last 25 %. Each service's threshold is the highest score of its held-out normal minutes, plus a margin of 1e-6 of that score. Held-out normal data never alerts.
  - The margin is there because ONNX Runtime's scores differ from scikit-learn's by about 2e-16. A threshold of the highest score plus one rounding step left that minute on the boundary, and the parity check failed in a test.
- **Unusual:** a held-out minute with an error line. It is not assumed normal, so it never sets the threshold, and it is reported. The baseline has 2: the orders-db timeout at 10:42 UTC, in shop-orders and shop-storefront. PCA alerts on both; Isolation Forest on neither.
- **Skipped:** a minute next to a gap (cut short), or labelled with a fault.

### What each model can notice

**Probes** change each held-out normal minute on purpose and count how many alert. They come from `PROBES` and are part of the [results](../results/shop-windows.md), regenerated by every run:

| Change                              | PCA, per service (orders, payments, storefront) | Isolation Forest |
| ----------------------------------- | ----------------------------------------------- | ---------------- |
| every request 500 ms slower         | 100 %, 100 %, 100 %                             | 50 %, 0 %, 10 %  |
| 5 more lines of an error never seen | 100 %, 100 %, 100 %                             | 0 %, 0 %, 0 %    |
| silent: no lines at all             | 100 %, **0 %**, 100 %                           | 0 %, 0 %, 0 %    |
| twice as many of every line         | 20 %, 16 %, 67 %                                | 16 %, 19 %, 35 % |

**The dev set's real faults** (a fault is caught when any window labelled with it alerts):

| Model            | Faults caught | Alarms outside faults                                            |
| ---------------- | ------------- | ---------------------------------------------------------------- |
| PCA residual     | 11 of 12      | 6: every service at 09:47 and at 10:43, when the stack restarted |
| Isolation Forest | 1 of 12       | 0                                                                |

PCA residual misses fault 3, a `slow_payments` stopped after 4 s.

_Changed on 2026-12-21._ These numbers were first 9 of 9 and 1 of 9. The dev set's faults were started by hand, less than the 120 s margin apart, and where two faults' spans overlapped a row, the export gave it to the earliest. So a fault's own minutes often went to the fault before it: fault 2's outage (09:48:51 to 09:49:05) fell in fault 1's margin, and was counted as fault 1's. The export now gives such a row to the latest fault, the one running then (ADR 0032), and the dev set was exported again. Fault 1 (a crash of 21 s) now labels no window: fault 2 started within the same minute.

**Why Isolation Forest misses them.** Its random splits only use features that vary in the training data, and only within the range seen there. A column that was always 0, such as `errors` or `unseen`, is never split on. So in a burst of new errors, only the extra lines can move the score: the error and unseen counts cannot, and a test checks that they leave it exactly the same. A minute far outside the training range (silence, slow requests) lands in the same leaf as the most extreme normal minute, so it isolates no faster. PCA residual measures how far a minute falls outside the directions normal minutes vary in, so anything new adds to its score.

### The deployed files

`ml/data/models/shop_windows/` (gitignored, made by the stage):

- **`<service>.onnx`:** the PCA residual graph (weights, mean, kept axes), with its service, threshold and window length in the metadata.
- **`windows.json`:** the manifest the detector reads. Per service, it gives the file, its sha256, its threshold and its feature names, in order (`keys_of` turns the names back into keys). It also holds the alert rule `score >= threshold`, the baseline's period and sha256, the parity results and the git commit.
- **`report.json`:** everything above, including Isolation Forest's thresholds and the dev-set results.

Before writing, the stage scores every baseline and dev minute with both scikit-learn and ONNX Runtime. It fails if the scores differ by more than 1e-9 (relative) or if any alert differs. They differ by at most 4.3e-16, and no alert differs.

### The registry

`task ml:register-shop` registers the folder in MLflow:

- **What gets registered:** the registered model `shop_windows`; one version is the whole folder, logged by a run in the experiment `shop_registry`.
- **Tags:** the model, the thresholds per service, the baseline's period and hash, the alert rule, the git commit, and the dev-set result (`11/12`).
- **One version per set of files:** registering the same `windows.json` again keeps its version, found by the manifest's sha256.
- **Champion:** the alias `champion` points at the latest registration. Unlike HDFS (ADR 0011), there is no contest, because there is one deployed model.
- **Fetching:** downloading a version by its alias checks every file against the tags and the manifest.

## Consequences

- **The plan changes.** Task 5.3 (b) now reads "PCA residual per service, compared with Isolation Forest", and links here.
- **The detector (5.4) must build the same rows.** It reads the keys and feature order from `windows.json`, builds each service-minute as `feature_matrix` does, and runs the ONNX file. A test there must give the same rows as this code for the same lines.
- **Restarts alert.** Start-up lines are not in the baseline: the runbook trims the run's edges. So a restarted service's first minute has unseen lines. That is right when a crash restarted it, but the dev set's 6 alarms outside faults are the two times the stack itself was restarted. The campaign (5.6) runs without such restarts. A planned deploy would need the detector to hold alerts for a minute, which is task 5.4's call.
- **A silent service is a weak signal on its own.** PCA residual misses a change along the directions normal minutes vary in. Silence is the average minute scaled down to nothing, and quiet night minutes lie on that path. A silent minute scores 1.0 in shop-payments (threshold 2.03), 2.01 in shop-orders (2.00, only just) and 6.9 in shop-storefront (4.38).
  - **Crashes are still caught, through what the crash causes:** callers' failed requests, and the restart's start-up lines. Of the dev set's `payments_crash` faults, 8 alerted in all three services and 9 in shop-payments (fault 1 labels no window of its own, below).
  - **If 5.6 shows missed crashes,** add Hotelling's T² as a second score: the distance inside the kept directions, the usual partner of the residual.
- **A much busier day alerts.** Twice the usual lines alerts 16–67 % of minutes. The baseline's squeezed day covers the shop's normal peaks, but a load test would raise alarms.
- **The thresholds rest on one day.** The held-out quarter is the last 6 hours of the baseline. A new baseline means a new export, then `task ml:train-shop` and `task ml:register-shop`.
- **No `skl2onnx`:** Isolation Forest is never exported, so nothing new is downloaded.
- **The exports are not tracked.** The baseline (20 MB) and the dev set stay gitignored in `ml/data/processed/shop/`, as ADR 0032 left them. With no DVC remote, DVC's cache would only be a second copy on the same disk. `dvc.lock` (md5) and `windows.json` (sha256) record exactly which files a result came from. The DVC stage lists both exports as inputs, so on a machine without them, `dvc repro` stops at this stage.

## Alternatives considered

- **Isolation Forest, as planned:** 1 of 12 real faults, and blind by design to new error lines (above).
- **Isolation Forest plus a rule for values outside the training range:** a prototype caught 3 of the 9 faults that labelled windows then. The rule's own threshold, set on held-out data, had to be wide enough to let normal held-out minutes through.
- **PCA residual on raw counts (no weighting):** milliseconds dominate the variance, and changes in the counts are hidden (17.5 % against 80 % in the test above).
- **Thresholds from the dev set's labels** (best F1, say): 12 faults are too few to tune on, and the labels are kept for measuring.
- **A fixed false-alarm rate on held-out data** (such as its 99th percentile): with about 350 held-out minutes per service, that budgets 3 or 4 alarms in held-out normal data per service. The highest held-out score allows none there, which suits an alerting system that pages a person.
- **One model for all services:** their keys and volumes differ (6, 7 and 19 keys; medians of 21, 26 and 211 lines a minute), and a per-service model says which service is unusual.
