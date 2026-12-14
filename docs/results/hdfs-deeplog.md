# HDFS_v1: DeepLog

A sequence model next to the count-based baselines: how it was built and tuned on the validation split, and what the one-time test evaluation showed. The numbers for every model are in the generated [benchmark](hdfs-benchmark.md); the design choices are in ADR [0009](../adr/0009-deeplog.md).

Reproduce (from the repo root): `task ml:repro` runs the whole pipeline, including the `train_deep` stage. `task ml:train-deep` runs only this model. The model is served as ONNX; its export and parity check are in [hdfs-onnx.md](hdfs-onnx.md).

## How it works

DeepLog (Du, Li, Zheng & Srikumar, CCS 2017) reads a session one template at a time:

1. At every position, an LSTM looks at the previous 10 templates and ranks all 20 possible next ones: the 19 templates seen in normal training, plus "the session ends here".
2. The template that really came next gets its rank: 1 if it was the model's first guess.
3. The session's score is its **worst rank**. A template the model never saw in a normal session scores 21, worse than any guess.

The paper's rule raises an alert when the real next template is not among the top _g_ = 9 guesses. As for every model, the threshold used in the benchmark is the one with the best F1 on validation (ADR [0005](../adr/0005-evaluation-protocol.md)).

Unlike the baselines, DeepLog sees the **order** of events, not just how often each one occurs.

## Training

| What                                             | Value                                              |
| ------------------------------------------------ | -------------------------------------------------- |
| Training sessions                                | 333,879, all normal (13,578 distinct sequences)    |
| Training windows                                 | 7,424,740, of which 33,661 distinct (window, next) |
| Vocabulary                                       | 19 templates + end token (+ padding, unknown)      |
| Model                                            | embedding 16 → 2-layer LSTM (64) → 22 outputs      |
| Model file                                       | `deeplog.pt`, 228 KB                               |
| Fit time (laptop CPU, 30 epochs)                 | 75–81 s                                            |
| Final training loss / lowest possible on windows | 0.407 / 0.248 (the entropy of the next template)   |

Training runs on the distinct windows, each weighted by how often it occurs. This gives the same loss as training on all 7.4 million, about 200 times faster (ADR [0009](../adr/0009-deeplog.md)).

The **lowest possible loss** is above zero: the same 10 templates are followed by different next templates in different normal sessions. One reason is that the three datanodes of a block write their messages concurrently, so their order varies. No model can predict that, so 0.248 is the floor. The model's 0.407 shows it has not learned every rare continuation; this matters below.

## Choices made on validation

**End token and weighting:** see the comparison table in ADR [0009](../adr/0009-deeplog.md). The end token lifts val AP from 0.82 to 0.93.

**The threshold, or g.** With the final model, on the validation split (4,000 anomalies among 115,012 sessions):

| Rule                                  | Threshold | Val precision | Val recall | Val F1    |
| ------------------------------------- | --------: | ------------: | ---------: | --------- |
| the paper's g = 9 (alert if rank > 9) |       9.5 |         0.897 |      0.890 | 0.894     |
| **best F1 on validation: g = 7**      |   **7.5** |     **0.887** |  **1.000** | **0.940** |

The paper's g = 9 misses 439 validation anomalies, and all of them are the same kind of session: **cut off after 2 lines** ("Receiving block" and "allocateBlock", in either order). For these, "the session ends here" is the model's 8th guess, so only g ≤ 7 catches them. That is the end token at work: without it, these sessions look like the normal start of a session.

## Test: used once

With the threshold fixed at 7.5:

| Model          | Test precision | Test recall | Test F1                  | Test AP | False alerts |
| -------------- | -------------: | ----------: | ------------------------ | ------: | -----------: |
| PCA residual   |          0.997 |       0.963 | **0.979** [0.974, 0.984] |  0.9713 |            5 |
| DeepLog (LSTM) |          0.709 |   **1.000** | **0.830** [0.819, 0.843] |  0.8623 |          688 |

- **DeepLog catches every one of the 1,680 test anomalies**, including the 63 that PCA misses.
- **It raises 688 false alerts:** 0.61 % of normal test sessions, against 0.004 % for PCA.
- 726 test anomalies (43 %) contain a template that never occurs in a normal training session, and score the maximum, 21.

By the protocol, the model is reported as it is and not changed because of these numbers.

## Why the false alerts (an explanation, not a fix)

Every test false alert was looked at after the evaluation, to learn from it. Nothing below changed the model.

- **The surprise is usually a rare but normal step.** In each false alert, the model ranks one template worse than 7th. Most often that template is:
  - `Transmitted block` (template 7, 257 of the 688 false alerts);
  - `ask … to replicate` (template 11, 177);
  - `allocateBlock` (template 2, 110).

  Templates 7 and 11 belong to HDFS **re-replication**, which only 0.27 % of normal training sessions contain.

- **Many of these exact sequences were seen in training.** 363 of the 688 (53 %) occur in normal training sessions, but rarely: a median of 33 times among 333,879. The model learns how _often_ each continuation happens, and the top-g rule turns "rare" into "wrong".
- **Others are a new order of a familiar mix.** 248 of the 688 (36 %) have exactly the template counts of some normal training session, in an order never seen. Counts cannot see order, so PCA flags only 5 of the 688.
- **Validation showed the same pattern, just smaller.** Template 7 is the most common surprise there too (232 of 509 false alerts), and precision was 0.887.
- **The test period has more of it.** Re-replication appears in 0.27 % of normal training sessions, 0.34 % of normal validation sessions, and 0.43 % of normal test sessions. So the effect grew.

## What could be tried next

Each of these would be a new experiment, with choices made on validation only. The current test numbers stay as they are.

- **Train closer to the loss floor** (more epochs or units), so rare continuations rank higher.
- **Use probabilities instead of ranks:** alert only when the real next template is truly improbable, not just outside the top g.
- **Combine with PCA.** DeepLog catches what PCA misses (cut-off sessions, wrong order). PCA is quiet on harmless reordering.
