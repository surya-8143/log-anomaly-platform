# HDFS_v1: baseline models

The first anomaly models on the HDFS_v1 event-count features: how they were built and tuned on the validation split, and what the one-time test evaluation showed. The numbers themselves are in the generated [benchmark](hdfs-benchmark.md).

Reproduce (from the repo root, after the steps in [hdfs-parsing.md](hdfs-parsing.md)): `task ml:featurize`, `task ml:train`, `task ml:evaluate`.

## Protocol

- **Features:** one row per block session; 51 columns (50 templates seen in training, plus one out-of-vocabulary column). See ADR [0003](../adr/0003-log-parsing-and-data-format.md).
- **Unsupervised models** (PCA, Isolation Forest) are fitted on the **333,879 normal training sessions only**: they learn what normal looks like and flag what does not fit.
- **The supervised reference** (logistic regression) is fitted on all 345,037 training sessions **with their labels**. It shows how much labels would buy. It is never deployed. See ADR [0004](../adr/0004-baseline-models-and-training-protocol.md).
- **Metric while developing:** average precision (AP) on the validation split (115,012 sessions, 4,000 anomalies). AP summarises the precision-recall curve, so it needs no threshold. A model that ranks every anomaly above every normal session scores 1.0; random scores give the anomaly rate, 0.035.
- **Test scores** are written to `scores.parquet` and were looked at once, in the evaluation (task 1.6), after every setting on this page was fixed.

## Validation results

| Model                                | Trained on                | Setting                                     | Fit time | Val AP     |
| ------------------------------------ | ------------------------- | ------------------------------------------- | -------: | ---------- |
| random scores                        | –                         | –                                           |        – | 0.035      |
| **PCA residual**                     | 333,879 normal sessions   | TF-IDF, 4 of 51 components (95 % variance)  |    1.8 s | **0.9480** |
| **Isolation Forest**                 | 333,879 normal sessions   | 300 trees, every normal session per tree    |   16.8 s | **0.6819** |
| logistic regression (reference only) | 345,037 sessions + labels | TF-IDF, standardised, balanced class weight |   19.1 s | 0.9985     |

Fit times are from one run on the laptop (i5-1235U, on mains power) and vary by about 2× between runs.

What to read from it:

- **PCA is already strong.** Normal HDFS sessions are very regular, so four directions describe 95 % of their variance. Anomalies leave that subspace and get a large residual.
- **The gap between PCA (0.948) and the reference (0.9985)** is what labels would buy. A real system has no labels, so PCA's number is the realistic one.
- **Isolation Forest is clearly weaker**, even after the fix below.

Each model also has its own "default" threshold: PCA's Q-statistic at 99.95 % (17.60 in TF-IDF units), scikit-learn's 0.5 rule for Isolation Forest, and probability 0.5 for the reference. The [benchmark](hdfs-benchmark.md) compares these with thresholds tuned on validation.

## Isolation Forest: the paper's default sub-sample is too small here

With the defaults from the original paper (Liu, Ting & Zhou, ICDM 2008: 100 trees, 256 sessions per tree), Isolation Forest reached a val AP of only **0.13**. The score direction was checked first: flipping the sign gives 0.023, worse than random, so higher scores do mean "more anomalous".

**The cause:** the 333,879 normal training sessions contain only **207 distinct event-count vectors**. Some of them are common, many are rare. A tree built on 256 random sessions never sees most of the rare-but-normal patterns, so they look isolated and score as anomalies. The 1,000 sessions that the 256-sample model ranked highest were 99.7 % normal, and shorter than usual (median 14 events, against 19 for a typical session).

Sweep on validation, AP for three random seeds:

| Sessions per tree        | Trees | Seed 0 | Seed 1 | Seed 2 | Model size |
| ------------------------ | ----: | -----: | -----: | -----: | ---------: |
| 256 (paper default)      |   100 | 0.1296 | 0.1358 | 0.1354 |     0.1 MB |
| 1,024                    |   100 | 0.2755 | 0.2652 | 0.2476 |            |
| 4,096                    |   100 | 0.3868 | 0.3884 | 0.5518 |            |
| 16,384                   |   100 | 0.6172 | 0.6229 | 0.6796 |            |
| 65,536                   |   100 | 0.7044 | 0.6353 | 0.7044 |            |
| 65,536                   |   300 | 0.6364 | 0.6328 | 0.6996 |     2.4 MB |
| all 333,879              |   100 | 0.6812 | 0.6834 | 0.7482 |     1.2 MB |
| **all 333,879 (chosen)** |   300 | 0.6819 | 0.6839 | 0.6835 | **3.6 MB** |

Model sizes are joblib files with `compress=3`.

**Chosen: every normal session in every tree, 300 trees.** It is not the single best cell (0.7482 was one lucky seed), but it is the one that gives the same answer on every seed. Choosing by the best seed would be tuning on noise.

Other things that were tried and made no real difference:

| Variant (256 per tree, 100 trees) | Val AP |
| --------------------------------- | -----: |
| raw counts                        | 0.1296 |
| TF-IDF weighting                  | 0.1296 |
| log(1 + count)                    | 0.1323 |
| presence only (count > 0)         | 0.1315 |

TF-IDF gives _exactly_ the same result. That is expected: a tree splits one column at a uniform random value between its minimum and maximum, so multiplying a column by a constant changes nothing.

**Caveat:** this setting was chosen on validation, so Isolation Forest's validation AP is slightly optimistic. The test split gives the unbiased number, and it turned out far lower (next section).

## The one-time test evaluation (task 1.6)

Each threshold was chosen on validation (best F1), then applied once to the test split, as set out in [ADR 0005](../adr/0005-evaluation-protocol.md). The full tables are in the [benchmark](hdfs-benchmark.md).

| Model                                        | Val F1 | Test F1 [95 % interval]  | Test false alerts |
| -------------------------------------------- | -----: | ------------------------ | ----------------: |
| PCA residual                                 |  0.890 | **0.979** [0.974, 0.984] |                 5 |
| Isolation Forest                             |  0.716 | **0.207** [0.192, 0.222] |             2,676 |
| Logistic regression (reference, uses labels) |  1.000 | 0.995 [0.993, 0.997]     |                 2 |

What to read from it:

- **PCA holds up, and it does not need labels.** Its own Q-statistic threshold, which uses no labels at all, gives test F1 0.974, almost the same as the tuned 0.979. That makes PCA the candidate for the live detector, which will have no labels.
- **PCA scores higher on test than on validation** (recall 0.963 against 0.820). Which anomalies occur changes from hour to hour, and the test hours' anomalies happen to be easier for it.
- **Isolation Forest collapses**, from F1 0.716 to 0.207.

### Why Isolation Forest collapsed: normal behaviour drifted

This was investigated after the test results were in, to explain them. Nothing was changed because of it.

Most of its test false alerts (2,167 of 2,676) are **one normal pattern that also appears in training**: a block written to three DataNodes (the usual T1–T5 events) plus one `Verification succeeded for <BLK>` (T13). That message comes from HDFS's block scanner, which re-checks stored blocks in the background.

| Split      | Normal sessions with this pattern | Share of normal sessions |
| ---------- | --------------------------------: | -----------------------: |
| train      |                             2,335 |                   0.70 % |
| validation |                               947 |                   0.85 % |
| test       |                             2,167 |                   1.91 % |

- Isolation Forest flags what is **rare**, and at 0.7 % of training this normal pattern is rare. On validation, the best-F1 threshold accepted its 947 false alerts as the price of catching anomalies.
- On test the pattern is more than twice as common, while anomalies are less than half as common (1.46 % against 3.48 %). The same threshold now gives mostly false alerts.
- The share grows split after split. A likely reason, not measured here: the scanner verifies a block only some time after it was written, so verifications pile up later in the trace.
- PCA is not fooled. The pattern is the normal write events plus one extra event, which stays close to the normal subspace, and PCA raises only 5 false alerts in total.

**Lessons:** rare is not the same as anomalous, and normal behaviour drifts over time. This is what the drift monitoring in Phase 12 is for, and it is why a model should be checked on later data than it was tuned on.
