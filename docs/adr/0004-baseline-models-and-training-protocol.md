# 4. Baseline models: one scoring interface, normal-only training, a labelled reference

- **Status:** Accepted
- **Date:** 2026-12-12

## Context

Phase 1 needs its first anomaly models, and several more will follow: DeepLog and LogBERT-lite in Phase 2, then retrained versions in Phase 12. They all have to be evaluated the same way (task 1.6) and later served by the same detector.

The live platform will have **no labels**: nobody tells it which sessions were anomalous. HDFS_v1 does have labels, and they are tempting to use. Used carelessly, they give numbers the real system can never reach.

Anomalies are rare (3.2–3.5 % of train and validation sessions), so a metric like accuracy or ROC AUC looks good even for a weak model.

## Decision

1. **One interface for every model:** `logad.models.AnomalyScorer`.
   - `fit(x, y=None)`, then `score(x)` returns one number per session; **higher means more anomalous**.
   - `default_threshold` is the model's own textbook rule (PCA's Q-statistic, Isolation Forest's 0.5 rule), or `None`. The evaluation also tunes a threshold on validation and reports both.
2. **Unsupervised models are fitted on normal training sessions only.** This is "novelty detection": learn what normal looks like, then flag what does not fit. In the live system, "normal" will mean a time window with no incidents.
3. **Logistic regression is trained with labels as a reference upper bound only.** It is named `logreg_reference`, marked `supervised = True`, and printed as `SUPERVISED REFERENCE`. It is never registered, exported or used for alerts.
4. **While developing, the metric is average precision on validation.** AP focuses on the rare anomaly class and needs no threshold. Test scores are written to disk but not read until task 1.6.
5. **Hyperparameters are chosen on validation**, and the choice is written up. For example, Isolation Forest sees every normal training session per tree instead of the paper's 256, which raises val AP from 0.13 to 0.68 (see [docs/results/hdfs-baselines.md](../results/hdfs-baselines.md)).
6. **Models are saved with joblib** (compressed) for offline use only. The detector will serve ONNX models instead.

## Consequences

- Evaluation (1.6) and the deep models (Phase 2) plug into the same `fit` / `score` contract, so the benchmark compares like with like.
- Results on validation are slightly optimistic for any model whose settings were chosen there. Only the one-time test evaluation is unbiased.
- Normal-only training needs a reliable "normal" set. On HDFS the labels provide it; in production, incident-free windows still contain some unnoticed anomalies, so live performance will be a little lower.
- joblib files are pickles, which can run code when loaded. Load only files this pipeline wrote.

## Alternatives considered

- **Fit unsupervised models on all training sessions, anomalies included** (the classic setting of He et al., ISSRE 2016): lets anomalies shape what "normal" means. A production retrain can exclude windows that had incidents, so normal-only matches how the platform will run.
- **Use logistic regression (or any supervised model) as the product model:** it scores best (val AP 0.9985), but it needs labels that the live system will not have.
- **ROC AUC as the development metric:** with 3 % positives, ROC AUC stays high even when most alerts would be false. AP drops sharply in that case.
- **Plain scikit-learn estimators as the interface:** they have no place for a model's own threshold rule or for the supervised flag that keeps the reference model out of production.
