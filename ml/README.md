# logad

The machine-learning package of the platform: **log** **a**nomaly **d**etection.

It turns raw logs into labelled template sequences, trains anomaly models on them and evaluates the models. The same parsing code is reused by the live `log-ingestor` service.

## Commands

Run from the repo root:

```sh
task ml:download     # fetch and verify Loghub HDFS_v1 into ml/data/raw/
task ml:export-shop  # the shop's own logs from platform-db (traces, windows, fault labels)
task ml:train-shop   # the shop's live models: windows (PCA per service, ONNX) and traces (known patterns)
task chaos:eval      # how well a chaos campaign's faults became incidents (docs/results/chaos-eval.md)
task ml:retrain      # train the live models again on what the detector kept, and compare (ADR 0105)
task ml:promote      # decide about a new model after its day beside the old one (ADR 0106)
task ml:gate         # train on a small real sample; fails if a model got worse (ADR 0083)
task ml:test         # run the logad tests
```

Or call the CLI directly from `ml/`: `uv run logad --help`.

Each retraining but a dry run is kept in platform-db, with who asked for it and what came of it (`logad/runs.py`), and the dashboard's page "Models" shows them. An admin can ask for one there ([ADR 0108](../docs/adr/0108-retraining-on-request.md)).

In a cluster the retraining and the decision run by themselves, in the image that `ml/Dockerfile` makes ([ADR 0107](../docs/adr/0107-the-retraining-by-the-clock.md)). The image has the extra `logad[retraining]` and nothing else: what only the HDFS benchmark needs is in `logad[benchmark]`, and PyTorch in `logad[train]`.

## Data

Raw and generated data live in `ml/data/` and are **not committed** (see `.gitignore`).

| Dataset | Source                                                                                     | License   | Size                         |
| ------- | ------------------------------------------------------------------------------------------ | --------- | ---------------------------- |
| HDFS_v1 | [Loghub on Zenodo](https://doi.org/10.5281/zenodo.8196385) (record 8196385, `HDFS_v1.zip`) | CC BY 4.0 | 178 MB zip, ~1.5 GB unpacked |

The shop's own dataset is made here, not downloaded. `logad export` (installed with `logad[platform]`) reads a period of the demo shop's logs from platform-db, keys every line (service, level, template, and route and status code for requests), and writes per-trace sequences and per-service one-minute windows into `ml/data/processed/shop/`, each row labelled with the chaos fault it overlaps. How and why: [ADR 0032](../docs/adr/0032-shop-dataset-export.md); recording a normal baseline: [the runbook](../docs/runbooks/shop-baseline.md).

The shop's window model is trained on that baseline (`logad train-shop-windows`, `ml/src/logad/shop_windows.py`): one PCA residual model per service, exported as ONNX with a manifest of its features and thresholds, and registered in MLflow as `shop_windows`. Isolation Forest is trained on the same minutes for comparison. Why, and how the threshold is set: [ADR 0033](../docs/adr/0033-shop-window-model.md); what it must not mind and what always alerts: [ADR 0095](../docs/adr/0095-what-the-window-model-must-not-mind.md); the numbers: [results](../docs/results/shop-windows.md).

The shop's trace model is trained on the same baseline (`logad train-shop-traces`, `ml/src/logad/shop_traces.py`): the known patterns of normal traces (a trace's keys, sorted), written as `traces.json` and registered in MLflow as `shop_traces`. A trace alerts when its pattern is not one of them. LogBERT-lite is trained on the same patterns for comparison. Why: [ADR 0034](../docs/adr/0034-shop-trace-model.md); the numbers: [results](../docs/results/shop-traces.md).

The whole platform is evaluated on a chaos campaign (`logad chaos-eval`, `ml/src/logad/chaos_eval.py`): it reads the campaign's faults, the correlator's incidents and the detector's scored minutes from platform-db, and gives incident recall and precision, false alarms per hour of normal traffic, and time-to-detect, per scenario. How faults and incidents are matched: [ADR 0043](../docs/adr/0043-chaos-evaluation.md); running a campaign: [the runbook](../docs/runbooks/chaos-eval.md).

Loghub: Jieming Zhu, Shilin He, Pinjia He, Jinyang Liu, Michael R. Lyu. _Loghub: A Large Collection of System Log Datasets for AI-driven Log Analytics._ ISSRE 2023.
