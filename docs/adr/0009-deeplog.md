# 9. DeepLog: a next-template LSTM, trained on counted windows, with an end token

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

The Phase 1 baselines look at _how often_ each template occurs in a session (event counts). They cannot see the _order_. DeepLog (Du, Li, Zheng & Srikumar, CCS 2017) is the standard sequence model for log anomalies. An LSTM learns which template usually comes next. A session is anomalous when something it did not expect happens.

Constraints:

- **No GPU** (i5-1235U laptop), so training must be cheap on a CPU.
- **Services use ONNX Runtime only**, so PyTorch must stay out of anything a service imports.
- **Results must be reproducible** under DVC.
- **Choices are made on validation only** (ADR 0005).

## Decision

**The model is the paper's HDFS setup:**

- a window of h = 10 templates;
- a 2-layer LSTM with 64 hidden units;
- the top-g rule with g = 9 as the model's own threshold.

Inputs go through a 16-dimensional embedding. Adam starts at 0.003 and decays along a cosine over 30 epochs.

**Scoring.** At every position the model ranks every possible next template, and the true one gets a rank (1 = first guess). The session's score is its **worst rank**. A template never seen in normal training ranks last-plus-one. As with every model, the alert threshold is chosen on validation (ADR 0005). With whole-number ranks, a threshold of 7.5 is exactly "g = 7".

**Training data.**

- **Normal training sessions only;** the vocabulary comes from them too.
- **Windows are deduplicated.** The 333,879 normal training sessions give 7.4 million windows, but only 33,661 distinct (window, next template) pairs.
- **Each pair is weighted by its count.** This gives the same loss as training on every window, about 200 times faster: 30 epochs take about 80 s on the laptop CPU.

**An end-of-session token.** The model also predicts "the session ends here" after the last template, so a session that stops early is a surprise too. The paper has no such token.

**Two choices were made on validation.** These runs used 20 epochs at a constant learning rate, seed 0; the final settings (30 epochs, cosine decay) give val AP 0.9226 and best val F1 0.940.

| Variant                                     | Val AP     | Best val F1 |
| ------------------------------------------- | ---------- | ----------- |
| **end token, pairs weighted by count**      | **0.9287** | **0.940**   |
| no end token, weighted by count             | 0.8215     | 0.898       |
| end token, weight 1 + log(count)            | 0.6496     | 0.762       |
| end token, every distinct pair weighted 1.0 | 0.7224     | 0.769       |

The end token mainly catches cut-off sessions: 36.7 % of HDFS anomalies have only 2 or 4 lines. Flattening the weights throws away what "usual" means, and the model then accepts almost anything.

**Code layout:**

- `logad/sequences.py` holds the vocabulary, windowing, pair counting and ranking in NumPy only. The ONNX parity check (task 2.2) and a future detector reuse it without PyTorch.
- `logad/deeplog.py` holds the PyTorch model and training. PyTorch is in the `ml[train]` extra (CPU wheels from the PyTorch index on Linux).
- The DVC stage `train_deep` is separate from `train`, so the baselines do not depend on PyTorch.
- `evaluate` joins the score files of both stages.

**Reproducibility.** The weights and the shuffle are seeded, and PyTorch's deterministic algorithms are on during training. On one machine a re-run writes a byte-identical `deeplog.pt` and identical scores.

## Consequences

- DeepLog sits in the benchmark next to the baselines, with the same protocol, figure (colour fixed per model) and MLflow logging (`deeplog.pt` and `deeplog.json` are logged with its run).
- **Its test result is weaker than PCA's:** F1 0.830 against 0.979. It catches every test anomaly, but it raises 688 false alerts, against 5 for PCA. Most of them are rare but normal re-replication steps that a frequency-trained model ranks low. Details are in [hdfs-deeplog.md](../results/hdfs-deeplog.md). By ADR 0005, the model is not changed because of this.
- `task setup` and CI install the `train` extra. On Linux (CI) that is PyTorch's CPU-only build, much smaller than the default CUDA build; setup-uv caches it.
- `deeplog.pt` is a PyTorch state dict, loaded with `weights_only=True`. Task 2.2 exports it to ONNX for serving.
- Training on another machine (other CPU, other thread count) can give slightly different weights. The ranks, and so the scores, are robust to that, but not guaranteed identical.

## Alternatives considered

- **Train on every window (7.4 M per epoch):** the same loss, about 200 times slower.
- **Flat or log weights over distinct pairs:** clearly worse on validation (table above).
- **No end token (the paper's setup):** val AP 0.82 against 0.93. Cut-off sessions look normal to it.
- **Score with probabilities instead of ranks:** possible, but top-g is the method's own rule, and ranks are robust to small numeric differences between PyTorch and ONNX Runtime.
- **Train on Kaggle's GPU:** not needed for a model this size. Kaggle is kept for LogBERT-lite (task 2.4).
