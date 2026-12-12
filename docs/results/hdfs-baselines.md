# HDFS_v1: baseline models (validation only)

The first anomaly models on the HDFS_v1 event-count features, and how they rank the validation sessions. Test numbers come once, in task 1.6.

Reproduce (from the repo root, after the steps in [hdfs-parsing.md](hdfs-parsing.md)): `task ml:featurize`, `task ml:train`.

## Protocol

- **Features:** one row per block session; 51 columns (50 templates seen in training, plus one out-of-vocabulary column). See ADR [0003](../adr/0003-log-parsing-and-data-format.md).
- **Unsupervised models** (PCA, Isolation Forest) are fitted on the **333,879 normal training sessions only**: they learn what normal looks like and flag what does not fit.
- **The supervised reference** (logistic regression) is fitted on all 345,037 training sessions **with their labels**. It shows how much labels would buy. It is never deployed. See ADR [0004](../adr/0004-baseline-models-and-training-protocol.md).
- **Metric while developing:** average precision (AP) on the validation split (115,012 sessions, 4,000 anomalies). AP summarises the precision-recall curve, so it needs no threshold. A model that ranks every anomaly above every normal session scores 1.0; random scores give the anomaly rate, 0.035.
- **Test scores** are written to `scores.parquet` but not looked at until the evaluation in task 1.6.

## Results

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

Each model also has its own "default" threshold: PCA's Q-statistic at 99.95 % (17.60 in TF-IDF units), scikit-learn's 0.5 rule for Isolation Forest, and probability 0.5 for the reference. Task 1.6 compares these with thresholds tuned on validation.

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

**Caveat:** this setting was chosen on validation, so Isolation Forest's validation AP is slightly optimistic. The test split in task 1.6 gives the unbiased number.
