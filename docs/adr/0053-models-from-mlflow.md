# 53. The models page's data: MLflow's registry, and the detector's own events

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.3 (d) asks for the models: their versions, metrics and current champion, read from MLflow. The dashboard's Models page shows them, with champion and challenger (task 7.2).

The registry (ADR 0011, ADR 0038) holds three registered models. Read on the laptop on 2026-12-22:

| Model              | Aliases                  | Versions                                        |
| ------------------ | ------------------------ | ----------------------------------------------- |
| `hdfs_v1_detector` | champion 3, challenger 1 | 3 (LogBERT-lite), 2 (DeepLog), 1 (PCA residual) |
| `shop_windows`     | champion 2               | 2 and 1 (PCA residual per service)              |
| `shop_traces`      | champion 1               | 1 (known patterns)                              |

What makes the data easy to read:

- **logad writes everything a person needs as version tags.** That covers the title, the threshold, `val_f1`, `test_f1`, `val_average_precision`, `test_average_precision` and `dev_faults_caught`.
- **The registration runs hold no metrics.** The training runs, in other experiments, do, but no version links to them.

So two calls of MLflow's REST API give the whole page: the registered models with their aliases, and every model version with its tags.

The alias says which version should run. Only the detector knows which one did: it writes `detector.model_events` (ADR 0046). The two can differ:

- just after the alias moves, until the detector's next check (every 30 s);
- after a version is refused;
- while MLflow is down and the detector runs from its cache.

MLflow is in the `ml` Compose profile, and the API is in `api`. MLflow can be stopped while the rest runs.

## Decision

**`GET /models`**, for any signed-in user:

- Every registered model, by name, with:
  - its `aliases` (alias to version);
  - `champion`, the version the `champion` alias points at;
  - its `versions`, the newest first.
- Each version has:
  - its creation time, status, description and run;
  - the aliases on it;
  - `metrics`: the tags of its evaluation, those starting `val_`, `test_` or `dev_`, as logad wrote them;
  - `tags`: every other tag.
- **`running`** is the newest event of the detector that put a version to work: `loaded` or `cached` at start, or `swapped` while running. It gives the version, since when, and how. A `refused` version never judged, so it does not count. `running` is null for a model the detector never ran: the HDFS models are the benchmark's, not the shop's.
- **503 "model registry not reachable"** when MLflow cannot be asked, gives an error, or answers something that cannot be read. The warning in the log says why. Every other route keeps working; Compose gives `platform-api` no `depends_on` on MLflow.

**`GET /model-events`**: the detector's events, the newest first, in keyset pages on `event_id` (ADR 0051), filtered by `model` and `kind`.

**The client** (`registry.py`) uses httpx, as the detector does (ADR 0038), not the `mlflow` package:

- it reads 1,000 rows a page and follows MLflow's `next_page_token`;
- it stops with an error after 20 pages;
- it waits at most `REGISTRY_TIMEOUT_S` (5 s) for an answer;
- it reads MLflow's times, milliseconds since 1970, as UTC.

The API never writes to the registry: logad registers versions and moves aliases.

**Settings:** `REGISTRY_URL` (default `http://127.0.0.1:5000`; Compose `http://mlflow:5000`, a host MLflow's `--allowed-hosts` already lists) and `REGISTRY_TIMEOUT_S`.

**Measured** through the API on the laptop on 2026-12-22, signed in as the demo viewer: `GET /models` took 37 ms for 3 models and 6 versions, 5.7 KB.

## Consequences

- The page shows what should run (the alias) and what does run (the detector's events) side by side. A difference between them is visible, not hidden.
- Metrics are strings, as tags are: `0.9827` and also `11/12`. The dashboard shows them as they are, and can parse the numbers.
- A tag logad adds later shows up without a change here: under `metrics` if its name starts with `val_`, `test_` or `dev_`, otherwise under `tags`.
- Every `/models` request asks MLflow twice. One user's page loads cost nothing. Task 6.5's rate limiting also bounds what the API asks of MLflow.
- Tests answer the two calls from a fake with MLflow's JSON shape, `api_testing.FakeMlflow`, and check the client against the real server once by hand. MLflow's image is 1.3 GB, too large for every test run.
- On the laptop, this check found the detector's migration 0003 (`model_events`) not yet applied, because the detector had not run since it merged. Compose's `detector-migrate` applies it at the next start. Task 6.5's `/readyz` should check that every table the API reads exists.

## Alternatives considered

- **The `mlflow` package.** It has the same two calls, but it is most of a 1.3 GB image. The detector made the same choice (ADR 0038).
- **The metrics of the training runs.** They are richer, but no registered version links to its training run. logad copies the scores that matter into the version's tags, and those are what the registry shows too.
- **Ask MLflow for the champion only, `registered-models/alias`.** One model at a time, and no challenger or history. The two searches give everything at once.
- **Keep a copy of the registry in platform-db.** `/models` would work with MLflow down, but the copy would need a writer to keep it fresh, and could be stale. The detector's events already keep what matters when MLflow is down: what ran.
