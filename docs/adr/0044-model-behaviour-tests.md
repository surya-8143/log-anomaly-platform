# 44. Model-behaviour tests: the deployed models on real minutes of a campaign

- **Status:** Accepted. The model of [ADR 0095](0095-what-the-window-model-must-not-mind.md) gets the known false alarm right, so its test no longer expects a failure. That record also adds two kinds of tests: normal minutes on a slightly slower machine, and with one service silent.
- **Date:** 2026-12-22

## Context

Task 5.7 asks for model-behaviour tests: "a known bad sequence is flagged, a known normal one isn't".

The detector's existing tests use models trained during the test on made-up traffic (the `trained` fixture, ADR 0035). They prove that the detector computes what `logad` computes. They do not prove that **the models actually deployed** flag a real fault and stay quiet on real normal traffic. Those are the versions MLflow's alias `champion` points at: `shop_windows` 2 and `shop_traces` 1.

Two things make that hard:

- **The deployed models are not in git.** They are DVC outputs in `ml/data/models/`, with no DVC remote ($0). CI cannot see them, and the end-to-end test (task 5.7, ADR 0045) needs them too.
- **Hand-made "bad sequences" test the author's idea of a fault.** The shop's real symptoms are often not what one would guess. A payments crash leaves no failed trace at all, and a memory leak shows nothing until the restart. Chaos campaign 4 (ADR 0043) recorded real faults and real normal traffic, each with the verdicts the live detector gave.

On 2026-12-22 the user chose to commit a copy of the deployed models, and real traffic recorded in campaign 4.

## Decision

**A copy of the deployed models** is committed in `services/detector/tests/fixtures/deployed/`: `shop_windows/` (3 ONNX files, `windows.json`, `report.json`) and `shop_traces/` (`traces.json`, `report.json`), about 30 KB.

- `task detector:copy-models` makes the copy from `ml/data/models/`. Those files were checked equal, byte for byte, to the champion versions in the detector's model cache.
- A test compares the copy with `ml/data/models/` when that folder exists, and fails with the command to run when they differ. In CI, where it does not exist, the test is skipped.

**Real minutes** are recorded by `logad record-behaviour` (`task ml:record-behaviour`, `ml/src/logad/behaviour.py`) from platform-db, one file per case, in `services/detector/tests/fixtures/recorded/campaign-<id>/`.

- **What a case holds:** one minute of the shop. That is every line written in it, plus every line of each trace with a line in it, from up to a minute either side, so no request is cut in two. Each line keeps only the fields the detector reads (`lines.line_from`): time, service, severity, template, and the attributes `method`, `route`, `status_code` and `duration_ms`.
- **The verdicts recorded with it:** which services' windows alerted in that minute (`detector.window_scores`), and which of its traces alerted (`detector.anomalies`).
- **The cases are chosen by rule, not by hand:**
  - `normal-quiet` and `normal-busy`: the quietest and the busiest minute that meets no fault's span (ADR 0043's rule, margin 120 s) and in which nothing alerted.
  - `false-alarm`: the normal minute whose window alerted most (its score furthest over its threshold). It is marked `known_wrong`.
  - One per scenario: that scenario's first fault in which a window alerted, and of that fault's span, the minute in which a window alerted most.

**The tests** (`services/detector/tests/test_behaviour.py`) replay each case through the detector's core (`Detector`), with the copy, as the live service reads lines:

- a normal minute must raise nothing, neither a window nor a trace;
- a fault's minute must raise something, and exactly the windows and traces the live detector raised in it;
- the `false-alarm` case must raise nothing either. The deployed models get that wrong, so the test is marked as an expected failure, **strict**: a model that gets it right makes the test pass, and the suite reports it;
- in plain words, from the plan: a checkout that failed on the database is flagged, with `shop-orders | error | database error` as a key never seen in training, and a paid checkout is not.

Campaign 4's recording has 9 cases: the 2 normal minutes, the false alarm (18:44, a storefront minute 3.1 times over its threshold), and the 6 scenarios. Replayed, all 8 that are not `known_wrong` give the live verdicts exactly.

## Consequences

- The deployed models are tested in CI on every pull request, and the end-to-end test can run them without MLflow.
- **After retraining**, the copy test fails until `task detector:copy-models` is run. Then the behaviour tests say what the new models do differently on real traffic: a fault no longer flagged, a normal minute that now alerts, or the false alarm fixed. Each failure is a decision for a person, not a number to update without looking.
- The expected verdicts are the live detector's, so these tests pin what the deployed models got right on real data. They are not a measure of quality; the campaign's evaluation (ADR 0043) is.
- A case from a new campaign can be added with `task ml:record-behaviour -- --campaign N`. That campaign's minutes have to be recorded before log-ingestor's retention drops them (7 days).
- The fixtures are byte-exact copies, so Prettier skips `services/detector/tests/fixtures/`.

## Alternatives considered

- **Read `ml/data/models/` directly and skip the tests in CI:** nothing would be committed, but CI would never run them, and the end-to-end test could not run in CI at all.
- **Train models during the test, on made-up traffic,** as the detector's other tests do: that tests the training code, not the deployed models. Real shop traffic would not match made-up models either.
- **Write the bad and normal sequences by hand:** they would be the author's guesses. Recorded minutes carry real symptoms, such as the payments crash with no failed trace and the memory leak's restart lines.
- **Fetch the champion from MLflow in the test:** the tests would need a running MLflow with the user's registry, which CI does not have.
- **Pin every window's score, not just its verdict:** a retrained model changes every score, and the useful question is whether it still flags the fault and stays quiet on normal traffic.
