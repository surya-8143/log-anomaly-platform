# 83. A change that makes the models worse fails the pull request

- **Status:** Accepted. Adds a gate to [ADR 0081](0081-ci-runs-what-a-change-can-affect.md)'s run. Since [ADR 0095](0095-what-the-window-model-must-not-mind.md) the shop's model is recorded with 10 of 12 faults.
- **Date:** 2026-12-24

## Context

The tests of `ml` check that the code does what it says. None of them checks that a model trained by it still finds anomalies. The published results came from runs on the laptop (`task ml:repro`), and a change that quietly made them worse would show only when somebody ran that again.

Task 9.3 asks for two things: on a pull request that changes `ml/`, train and evaluate on fixture data with an F1 gate; weekly, the full HDFS benchmark.

The fixture there was has 10 sessions, too few to train on. With 2 anomalies in the test split, the F1 of the same code moved between 0 and 1 with the choice of sessions.

## Decision

### The gate

`logad gate` (`task ml:gate`) trains and evaluates with the pipeline's own functions and `params.yaml` on a small real sample. It compares the results with `ml/reports/quality/metrics.json` and fails if one is worse than allowed. It takes about 30 seconds.

| Result                                      |                          Allowed |
| ------------------------------------------- | -------------------------------: |
| Templates the parser finds                  |                  exactly as many |
| F1 of each HDFS model                       | 0.05 less than recorded, no more |
| Faults that the shop's window model catches |                  no fewer, of 12 |
| Its alarms outside the faults               |                          no more |

**The sample** (`ml/tests/fixtures/quality`, 0.7 MB, cut by `ml/scripts/make_quality_sample.py`):

- **HDFS_v1:** 2,041 whole sessions, 39,596 lines, with 5 times as many anomalies as the log has. Its F1 are close to the full dataset's: 0.984 against 0.979 for PCA, 0.877 against 0.830 for DeepLog.
- **Every template of the full log is in it,** in at least 3 sessions where there are as many. 34 of the 53 are in fewer than 200 of the 575,061 sessions, most of them only in failures. A sample drawn at random had none of the "Interrupted." lines whose loss is the one parser mistake this project has made ([results](../results/hdfs-parsing.md)).
- **The shop's minutes:** what the platform's own window models learn from, and the labelled chaos checks. Trained on them, the gate gets exactly the published 11 of 12 faults. The plan asked for HDFS alone, but HDFS models are not what the platform runs.

**The tolerance is what chance does.** With another random seed and nothing else, DeepLog's F1 on such a sample was between 0.82 and 0.87. The other models have no such spread, and one tolerance for all is easier to reason about.

**To accept a lower result,** `task ml:gate -- --record` writes it down. The file is in the pull request, so the change is there to see and to explain.

### The benchmark

`logad benchmark` (`task ml:benchmark`) does the same on all of HDFS_v1 and compares with the published `ml/reports/hdfs_v1/metrics.json`, with a tolerance of 0.02. It fails when a model is worse, and GitHub then tells whoever last changed the schedule. LogBERT-lite is left out: it is trained on Kaggle's GPU ([ADR 0012](0012-logbert-lite-on-kaggle.md)).

It does not run `dvc repro`, whose last stages need Kaggle's file and would rewrite the published pages.

### The workflow

`ml.yml` holds both. `ci.yml` calls it as its job `ml` when `ml` is affected, so `ci` waits for the gate, as for the end-to-end tests ([ADR 0082](0082-one-outage-for-the-end-to-end-tests.md)). The benchmark runs on Mondays, and by hand. Both put their table on the run's summary page.

The dataset (178 MB) comes from Zenodo and is kept in GitHub's cache. Its checksum is verified on every run.

## What was checked

The benchmark reproduced every published number on the laptop, to the last digit, in 11 minutes. On GitHub's Linux machine it took 3, and one F1 differed: the logistic regression's, by 0.002. The gate gave the same results on both, and its job took 47 seconds in all.

12 mistakes were planted in the pipeline, one at a time. The gate caught 11, among them anomalies in the training data (PCA's F1 fell to 0.21), sessions cut short, a looser parser, too little training, and four wrong settings of the shop's model.

It missed one: the events of a session in the wrong order. DeepLog learned the wrong order as well as the right one, and lost 0.04. Two unit tests check that order.

## Consequences

- **A pull request that touches `ml/` is told what it did to the models,** in a table.
- **The gate sees large losses, not small ones.** One anomaly more or less is 0.016 of F1 on the sample. The benchmark is the finer measure.
- **The shop's trace model is not gated.** It is a list of the 15 known patterns, and its training data is 5 MB.
- **The cached dataset will often be gone.** GitHub keeps 10 GB of caches for a repository and drops those that nothing read for longest, or for 7 days. This one was at 10.9 GB, most of it installed packages, and the benchmark reads its dataset once a week. Then Zenodo is asked again, which took 54 seconds. The cache still serves runs close together.
- **GitHub stops the schedule** of a public repository after 60 days without activity in it, and says so by email.
- After retraining on new shop data, the sample is cut again and the results recorded.

## Alternatives considered

- **A fixed floor, such as F1 ≥ 0.9:** the models differ too much for one number, and a drop from 0.98 to 0.91 would pass.
- **Synthetic data:** small and free of licences, but its anomalies would be the ones we thought of.
- **The full dataset on every pull request:** 3 minutes of training turned out to be possible. But each run would depend on Zenodo or a cache, nobody could run it without the 178 MB, and it says nothing about the shop's models.
- **The gate as a test in `ml/tests`:** simpler, but a worse model would look like a broken test, without a table, and the Python 3.13 job would train a second time.
- **A report without a failure:** nobody reads a green run's page every week.
