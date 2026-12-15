# HDFS_v1: LogBERT-lite

A transformer next to DeepLog and the count-based baselines: how it was trained on Kaggle's free GPU, the one choice made on the validation split, and what the one-time test evaluation showed. The numbers for every model are in the generated [benchmark](hdfs-benchmark.md). The design choices are in ADR [0012](../adr/0012-logbert-lite-on-kaggle.md) (the model and the Kaggle workflow) and ADR [0013](../adr/0013-importing-external-models.md) (how the laptop checks what Kaggle made).

Reproduce:

- **On Kaggle:** run the notebook, following [the runbook](../runbooks/kaggle-logbert.md).
- **On the laptop:** `task ml:import-external` checks the downloaded zip and logs it to MLflow. `task ml:repro` then runs the `import_logbert` stage and the evaluation.
- **ONNX:** the notebook exports the model and checks it, and the import checks it again on the laptop ([hdfs-onnx.md](hdfs-onnx.md)).

## How it works

LogBERT (Guo, Yuan & Wu, IJCNN 2021) learns normal sessions by filling in gaps:

1. **Training:** about 30 % of the templates in a normal session are replaced by a "hidden" token. The transformer sees the whole session, before and after each gap, and learns to guess the hidden templates. It chooses from 20 candidates: the 19 templates seen in normal training, plus "the session ends here".
2. **Scoring:** each position of a session, the end included, is hidden once in turn. The model ranks the 20 candidates for that position.
3. **The score** is how many hidden templates were **not among the top _g_ guesses**. A template never seen in a normal session can never be guessed, so it always counts.

"Lite" means two parts of the paper are left out: the second training objective (a hypersphere around normal sessions) and the special summary token (ADR [0012](../adr/0012-logbert-lite-on-kaggle.md)).

Unlike DeepLog, which predicts each template from the ones **before** it, LogBERT sees both sides of a gap.

## Training, on Kaggle

| What                 | Value                                                                                                       |
| -------------------- | ----------------------------------------------------------------------------------------------------------- |
| Training sessions    | 333,879, all normal (13,578 distinct sequences)                                                             |
| Vocabulary           | 19 templates + end token (+ padding, unknown, hidden)                                                       |
| Model                | 4 transformer layers, width 128, 4 attention heads, feed-forward 256: 601,494 parameters                    |
| Training             | 20 epochs of 65,536 sessions, drawn in proportion to how often each occurs; AdamW, warm-up and cosine decay |
| Hardware             | Kaggle notebook, one Tesla T4 GPU (PyTorch 2.11, Python 3.13)                                               |
| Fit time             | **103 s** on the GPU; scoring validation and test took another 62 s on Kaggle's CPU                         |
| Training loss        | 1.01 after the first epoch, 0.083 at the end                                                                |
| Model files          | `logbert.pt` 2.42 MB, `logbert.onnx` 2.44 MB                                                                |
| Code that trained it | `logad` at commit `3256625`, recorded in `metrics.json`                                                     |

A CPU trial on the laptop before the Kaggle run, with a much smaller model, reached validation AP 0.839 (ADR [0012](../adr/0012-logbert-lite-on-kaggle.md)). The full model reaches 0.966.

**Before using the zip, the laptop checked it** (ADR [0013](../adr/0013-importing-external-models.md)):

- The same 230,024 validation and test sessions, in the same splits.
- ONNX Runtime on the laptop re-scored all 2,458 distinct sequences: no score differs from Kaggle's.
- The local labels give the validation AP that the notebook reported: 0.9658.

## The choice made on validation: g

How many guesses count as right was chosen by validation AP:

| g      |      1 |      **2** |      3 |      5 |      7 |      9 |
| ------ | -----: | ---------: | -----: | -----: | -----: | -----: |
| Val AP | 0.9516 | **0.9658** | 0.8789 | 0.4741 | 0.4517 | 0.3944 |

- **A large g loses the signal.** With 9 guesses out of 20, almost every hidden template is "guessed". Many sessions, normal or not, then score 0, and the score cannot rank them.
- **g = 1 is too strict.** Normal sessions have several reasonable orders, because a block's three datanodes report concurrently. With one guess, harmless alternatives become misses.

The threshold, chosen like every model's for the best validation F1, is 0.5: **an alert at the first miss**. On validation that gives precision 0.978, recall 0.987 and F1 0.983: 87 false alerts and 52 missed anomalies.

**48 of the 52 missed validation anomalies are the same kind of session:** cut off after 2 lines, with "allocateBlock" first and "Receiving block" second. For this pair, "the session ends here" is the model's 2nd guess, so g = 2 lets it pass. The other order (391 validation sessions) is caught, because there the end is only the 3rd guess. g = 1 would catch both orders, but it loses more elsewhere (val AP 0.952).

## Test: used once

With g = 2 and the threshold fixed at 0.5:

| Model          | Test precision | Test recall | Test F1                  | Test AP | False alerts |
| -------------- | -------------: | ----------: | ------------------------ | ------: | -----------: |
| PCA residual   |          0.997 |       0.963 | **0.979** [0.974, 0.984] |  0.9713 |            5 |
| DeepLog (LSTM) |          0.709 |   **1.000** | 0.830 [0.819, 0.843]     |  0.8623 |          688 |
| LogBERT-lite   |          0.869 |       0.970 | 0.916 [0.908, 0.925]     |  0.8359 |          246 |

- **LogBERT catches 1,629 of the 1,680 test anomalies (97.0 %).** That includes 62 of the 63 that PCA misses.
- **50 of its 51 misses are the cut-off session from validation** (allocateBlock, then Receiving block). PCA catches 50 of the 51, and DeepLog catches all of them.
- **726 test anomalies (43 %) contain a template never seen in a normal training session.** LogBERT catches every one of them, because such a template is always a miss.
- **It raises 246 false alerts:** 0.217 % of normal test sessions. That is between PCA (5) and DeepLog (688).
- **It does worse on test than on validation:** F1 drops from 0.983 to 0.916, and AP from 0.966 to 0.836. There are two reasons:
  - The test split has fewer anomalies (1.46 % against 3.48 %), so the same false-alert rate costs more precision.
  - The false-alert rate itself almost tripled, from 0.078 % to 0.217 % (see below).

By the protocol (ADR [0005](../adr/0005-evaluation-protocol.md)), the model is reported as it is and not changed because of these numbers.

## Why the false alerts (an explanation, not a fix)

Every test false alert was looked at after the evaluation, to learn from it. Nothing below changed the model.

- **They are mostly re-replication.** 208 of the 246 (85 %) are normal sessions in which HDFS copies the block to another datanode (templates 6, 7, 11 and 12). Such sessions are rare in training, and grow over time: 0.275 % of normal training sessions, 0.336 % of validation sessions, 0.431 % of test sessions.
- **LogBERT flags many of them, and more in the test period.** It flags 17.7 % of normal re-replication sessions in validation and 42.6 % in test. For all other normal sessions the rate is 0.019 % and 0.034 %.
- **Usually the order is new, not the steps.** 156 of the 246 have exactly the template counts of some normal training session, in an order never seen in training. Only 13 occur in training exactly as they are. Counts cannot see order, which is why PCA flags only 5 of the 246.
- **The templates most often missed are `addStoredBlock`** (template 5, in 175 of the 246), the namenode's note that a datanode now stores a copy of the block, **and `Transmitted block`** (template 7, in 121). Both are ordinary steps; in these sessions they stand where the model's top 2 guesses do not expect them.
- **DeepLog has the same blind spot.** It flags 224 of LogBERT's 246 false alerts. Both models learn the order of normal sessions, and both treat a rare order as wrong.

## Cost

| What          | LogBERT-lite                     | Compared with                   |
| ------------- | -------------------------------- | ------------------------------- |
| Training      | 103 s on a free Kaggle T4 GPU    | DeepLog: 98 s on the laptop CPU |
| File to serve | 2.44 MB ONNX                     | DeepLog 234 kB, PCA 5 kB        |
| One session   | 9.7 ms (p95 14.7 ms), one thread | DeepLog 0.49 ms, PCA 0.017 ms   |

Scoring hides each of a session's positions in turn: a 20-token session becomes 20 inputs of 20 tokens, so the work grows with the square of the session's length. That makes LogBERT the slowest model here to score: about 100 sessions per second on one thread. HDFS_v1 produced about 4 new sessions per second (575,061 sessions in 38.7 hours), so one thread keeps up 25 times over. Details are in [hdfs-onnx.md](hdfs-onnx.md).

## What could be tried next

Each of these would be a new experiment, with choices made on validation only. The current test numbers stay as they are.

- **Give rare normal sessions more weight in training,** so re-replication orders become familiar. Training draws sessions in proportion to their counts: over the whole run, a sequence seen 3 times is drawn about 12 times, the most common one about 200,000 times.
- **Use a separate g for the end token,** so that a session cut off early counts as a miss even when its end is the 2nd guess.
- **Use probabilities instead of ranks:** alert only when the real template is truly improbable, not just outside the top g.
- **Combine with PCA.** The two make different mistakes: LogBERT catches 62 of PCA's 63 misses, and PCA flags only 5 of LogBERT's 246 false alerts. How to combine them would have to be chosen on validation.
