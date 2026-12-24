# The quality gate's sample

What `logad gate` trains on ([ADR 0083](../../../../docs/adr/0083-quality-gate-for-the-models.md)). Its results are recorded in `ml/reports/quality/metrics.json`.

## `hdfs/`: 2,041 sessions of Loghub HDFS_v1

`HDFS.log.xz` has every line of those sessions, unchanged and in the log's order; `anomaly_label.csv` has their labels.

- **Not a fair sample:** anomalies are kept 5 times as often as they occur, and every template of the full log is in it. Results on it say whether something changed, not how good a model is ([benchmark](../../../../docs/results/hdfs-benchmark.md)).
- **Source:** Loghub HDFS_v1, Zenodo record [10.5281/zenodo.8196385](https://doi.org/10.5281/zenodo.8196385), by Jieming Zhu, Shilin He, Pinjia He, Jinyang Liu and Michael R. Lyu.
- **License:** [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The lines are unchanged; only a subset was selected.

## `shop/`: minutes of the demo shop

Made by this project (`logad export`, [ADR 0032](../../../../docs/adr/0032-shop-dataset-export.md)): `baseline/` is a day of normal traffic, one row per service and minute, and `chaos-checks/` the labelled faults of 2026-12-16.

## Cut it again

From `ml/`, after `task ml:repro` and `task ml:export-shop`: `uv run python scripts/make_quality_sample.py`, then `task ml:gate -- --record`.
