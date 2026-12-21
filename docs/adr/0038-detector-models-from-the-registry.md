# 38. The detector's models from MLflow: `champion` at start, asked again every 30 s, swapped between batches

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

`logad` registers both live models in MLflow (ADR 0033, 0034): `shop_windows` and `shop_traces`. Each version is one folder of files logged by one run, tagged with the sha256 of its manifest (`windows.json`, `traces.json`), and the alias `champion` points at the version to run. Until now the detector (ADR 0037) read two folders mounted from the laptop. A new model meant copying files and restarting it, and the registry said nothing about what was actually running.

Four things shape how it should load them instead:

- **Nobody watches it.** A new champion should be running within a minute of `task ml:register-shop`, without a restart: a restart loses the open minute and makes the next one a warm-up (ADR 0035).
- **MLflow is not always there.** It is its own Compose profile (`ml`, about 380 MB with its database), and the detector must keep judging while it is down or restarting.
- **A version can be bad.** A file can be cut short or not match its manifest, or an ONNX file can fail to load. That must not stop detection.
- **The image stays small** (ADR 0037): runtime packages only.

## Decision

**At start, the detector loads the versions `champion` points at, through MLflow's REST API, and keeps their files in a cache folder. It asks again every 30 s and swaps in a version the alias has moved to, between two batches. A version whose files fail their checks is refused, and the models running stay.** The code is `champion.py`; the settings are `MODELS_FROM=registry` (the default), `REGISTRY_URL`, `MODEL_ALIAS`, `MODEL_CACHE_DIR` and `MODEL_CHECK_S`.

### Asking MLflow

- **Three REST calls with httpx, not the `mlflow` package:**
  - `registered-models/alias` gives the version (its number, run, source and tags);
  - `artifacts/list` lists the run's files;
  - each file comes through the tracking server's artifact proxy (`mlflow-artifacts`, served with `--serve-artifacts`).
- **Only what `logad` registers is used:**
  - the files must be in the version's own run (`runs:/<run>/model`), served by the tracking server, with a `sha256` tag;
  - every listed name is checked before any file is written, so a name that would leave the version's folder (`model/../..`) downloads nothing.
- **MLflow 3.18 checks the `Host` header** against DNS rebinding. By default it answers only localhost and private IP addresses, so Compose adds `--allowed-hosts=…,mlflow:5000`: the name the detector uses on Compose's network.

### The cache

- **A version's files go into a new folder first.** It takes the version's number as its name only once the manifest matches the tag, and then `models.py` checks every other file against the manifest (ADR 0035). A download cut short never looks complete.
- **`loaded.json`** in each model's folder names the version loaded last. Once a new version is loaded, the copies of other versions are deleted. The files are small: about 30 KB for both models.
- In Compose the cache is the volume `detector-models` (`/var/lib/detector/models`). On the laptop it is `.cache/detector-models`.

### At start

- **Each model on its own:** the version `champion` points at. If the registry cannot be asked, or that version fails its checks, the version loaded last is used, from the cache, with a warning. With nothing cached, the detector stops with exit code 1 ("models not loaded"), and Compose starts it again.
- **The models load under the detector's lock** (ADR 0037), so a second copy waiting for the lock does not touch the cache.

### While running

- **A chore of the batch loop**, like the lag update, asks every `MODEL_CHECK_S` seconds (30 by default). A swap therefore happens between batches, never inside one. Windows and traces still open are judged by the models loaded when they close (ADR 0035's `Detector.swap`); every scored window and every anomaly carries the version that judged it (ADR 0036's `model_version`).
- **Only the model whose alias moved is fetched and loaded again.** Moving the alias back to an older version rolls back the same way.
- **The registry unreachable, or a download cut short:** a warning and `detector_registry_errors_total`; it asks again at the next check.
- **A version that fails its checks** is refused for the life of the process: the manifest against its tag, a file against the manifest, or an ONNX file that does not load. It is logged as an error and counted in `detector_model_versions_refused_total{model}`, and the running models stay. Its files will not change, so it is never fetched again. A restart tries it once more, then falls back to the cache.
- **A window model with another window length cannot be swapped in,** because the minutes already open were cut for the old length. The detector stops (`WindowLengthChangedError`, exit code 1), and Compose starts it again with the new model.
- **Metrics:** `detector_model_version{model}`, `detector_model_reloads_total{model}`, and each service's threshold.

`MODELS_FROM=folders` keeps the old way (`TRACES_DIR`, `WINDOWS_DIR`): for most tests, and for a model not registered yet.

## Consequences

- **Deploying a model is `task ml:register-shop`.** Within 30 s the detector runs it, without a restart. Rolling back is moving the alias.
- **The detector needs MLflow for its first start:** Compose's `detector` now depends on `mlflow` (`task up PROFILES=shop,pipeline,ml,detector`). After that, MLflow can be down: the detector keeps its models, and a restart loads them from the volume.
- **What runs can be told from outside:** the version gauges, the log line `model reloaded`, and `model_version` on every row.
- **A swap pauses the loop briefly:** a few ONNX sessions load in the loop's thread. The files are kilobytes, so the pause is a few milliseconds.
- **Tests:**
  - a fake MLflow (httpx's `MockTransport`, `detector_testing.FakeMlflow`) for every way a version or the registry can fail;
  - a real MLflow from the stack's image (with SQLite in place of its Postgres) for the REST calls, with versions registered by `logad`;
  - `test_service.py` swaps a champion registered while the detector runs, against Redpanda and Postgres too.
  - CI builds the MLflow image before the tests.

## Alternatives considered

- **The `mlflow` package** (`mlflow.artifacts.download_artifacts("models:/…@champion")`) does all of this in one call. But even `mlflow-skinny` brings 42 packages, 29 of them new to the detector's image (the Databricks SDK, FastAPI, GitPython, OpenTelemetry and others), for three GET calls. `logad` keeps using it on the training side.
- **MLflow's webhooks** (push instead of poll): the detector would have to expose an endpoint MLflow can reach, and it would still need to ask after its own downtime, when deliveries were missed. A delay of up to 30 s does not matter for a model change.
- **Restarting the detector when the alias moves** (a watcher, or Compose): each change would lose the open minute and a warm-up minute, and the watcher would need Docker's API.
- **Models baked into the image:** a new model would mean a new image and a deploy, and the image would no longer be the same in every environment. The registry is already the record of which version is live.
- **Keeping the mounted folders:** they depend on files on the laptop that no registry records, and Kubernetes (Phase 10) has no such folder.
