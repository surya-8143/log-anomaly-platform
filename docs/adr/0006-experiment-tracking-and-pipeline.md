# 6. MLflow for experiment tracking, DVC for the data pipeline

- **Status:** Accepted
- **Date:** 2026-12-12

## Context

Phase 1 now has six steps (download, parse, sessionize, featurize, train, evaluate), several settings that change the results, and a benchmark that has to stay reproducible. Two questions follow:

1. **What produced this number?** Which code, data and settings gave this F1, and how does it compare with the last run?
2. **What must re-run after a change?** Re-parsing 11 million lines takes about 5 minutes; changing a model setting should not trigger it.

Constraints: $0 (no paid or hosted service), Windows host, 16 GB RAM, and data too large to commit to git.

## Decision

1. **DVC runs the pipeline.** `ml/dvc.yaml` lists the stages with their code, data and settings; `ml/params.yaml` holds every setting; `dvc.lock` (committed) records the hash of every input and output. `task ml:repro` (`dvc repro`) re-runs only the stages whose inputs changed. `task ml:metrics` (`dvc metrics diff`) compares the headline metrics (`ml/reports/hdfs_v1/metrics.json`, committed) with the last commit.
   - **No DVC cache or remote** (`cache: false` on every data output). The data is public, pinned by checksum and rebuilt by the pipeline, so a second copy of about 2 GB would only fill the disk. DVC still hashes the outputs, so it knows when something changed.
   - The download stage's output is `persist: true`: DVC never deletes the raw data before a re-run, because downloading again needs the user's approval.
2. **MLflow records each evaluation.** `logad evaluate` logs one parent run (all settings, git commit, benchmark page, figures, metrics files) and one child run per model (its settings, validation and test metrics, model file) to the experiment `hdfs_v1`.
   - The server runs in Docker Compose (profile `ml`) with a Postgres database and a volume for files; only this machine can reach it (`127.0.0.1:5000`). The image is `python:3.12-slim` plus `mlflow` and the Postgres driver (`psycopg2`), which the official image lacks.
   - The database address names the driver (`postgresql+psycopg2://`), because SQLAlchemy 2.1 otherwise picks psycopg 3, which the image does not have.
   - The server runs one worker with background jobs off (`MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false`). With the defaults it used more than its 1 GB limit and kept restarting; this way it idles at about 360 MB.
   - The client is `mlflow-skinny`, the small logging-only package.
   - Logging is on when `MLFLOW_TRACKING_URI` is set (in `.env`). If the server is not running, the pipeline still finishes and prints a warning.
   - The address is `http://127.0.0.1:5000`, not `localhost`: on Windows, Python tries IPv6 first for `localhost` and waits about 2 seconds per connection before falling back.
3. **No usage telemetry:** DVC analytics are off in the repo's `.dvc/config`; `.env` and the server image set `MLFLOW_DISABLE_TELEMETRY=true` and `DO_NOT_TRACK=1`.
   - _Added 2026-12-24:_ ONNX Runtime 1.32 reports its usage to Microsoft by default, on Linux too, so the running detector did. The packages `detector` and `logad` now set `ORT_DISABLE_TELEMETRY=1` before they load it. In a container where a local server stood in for Microsoft's, it connected within 10 seconds by default, and also after its own `disable_telemetry_events()`. With the variable it did not connect.
4. **Dependency override:** drain3 0.9.11 (unmaintained) pins `cachetools==4.2.1`, which conflicts with `mlflow-skinny`. The root `pyproject.toml` overrides it to `cachetools>=5,<8`. drain3 uses only `LRUCache` and `cachedmethod`, which newer versions still provide; the parser tests and a full re-parse showed identical output.

## Consequences

- Any number in the docs can be traced: the git commit gives the code, `dvc.lock` the data and settings, and the MLflow run the full metrics and model files.
- Without a DVC remote, another machine rebuilds the data by running the pipeline (download included) instead of pulling it.
- Stage dependencies list each stage's own modules. A change to `cli.py` or to library versions (`uv.lock`) does not re-run anything on its own; run `dvc repro --force` after such changes.
- MLflow keeps its data in Docker volumes. `task down` keeps them; `docker compose --profile ml down -v` deletes them.
- MLflow 3 refuses a plain-folder store by default, so the tests opt in (`MLFLOW_ALLOW_FILE_STORE=true`) to a throwaway temp folder and need no server.
- DVC hashes exact bytes, so every text output is written as UTF-8 with LF line endings (`logad.files`), on Windows too. Otherwise Windows would write CRLF, and the hashes in `dvc.lock` would differ between Windows and Linux for the same results.
- Under DVC, output goes to a pipe, which on Windows uses the cp1252 code page. MLflow prints an emoji after each run, which crashed the first full run. `logad` now switches its output to UTF-8 at startup.

## Alternatives considered

- **Weights & Biases or Neptune:** hosted and polished, but accounts, limits on free tiers, and data leaving the machine. MLflow is open source and runs locally for free.
- **MLflow with a plain-folder or SQLite store, no server:** simpler, but MLflow 3 is moving away from folder stores, and Phase 2 needs the model registry that the server provides.
- **Only Task (no DVC):** Task can skip tasks by file timestamps, but it does not hash data, record what produced what, or diff metrics between commits.
- **Airflow, Prefect or Kubeflow:** built for scheduled pipelines on clusters; far too heavy for a laptop and for six steps.
- **DVC with a cache and a free remote (e.g. Google Drive):** would share data between machines, but needs an account and gains little for a public, checksum-pinned dataset.
