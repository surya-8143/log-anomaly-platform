# logad

The machine-learning package of the platform: **log** **a**nomaly **d**etection.

It turns raw logs into labelled template sequences, trains anomaly models on them and evaluates the models. The same parsing code is reused by the live `log-ingestor` service.

## Commands

Run from the repo root:

```sh
task ml:download   # fetch and verify Loghub HDFS_v1 into ml/data/raw/
task ml:test       # run the logad tests
```

Or call the CLI directly from `ml/`: `uv run logad --help`.

## Data

Raw and generated data live in `ml/data/` and are **not committed** (see `.gitignore`).

| Dataset | Source                                                                                     | License   | Size                         |
| ------- | ------------------------------------------------------------------------------------------ | --------- | ---------------------------- |
| HDFS_v1 | [Loghub on Zenodo](https://doi.org/10.5281/zenodo.8196385) (record 8196385, `HDFS_v1.zip`) | CC BY 4.0 | 178 MB zip, ~1.5 GB unpacked |

Loghub: Jieming Zhu, Shilin He, Pinjia He, Jinyang Liu, Michael R. Lyu. _Loghub: A Large Collection of System Log Datasets for AI-driven Log Analytics._ ISSRE 2023.
