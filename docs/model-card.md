# Model card: HDFS_v1 block-session anomaly detector

The registered model `hdfs_v1_detector` in MLflow has two aliases:

| Alias          | Model                           | What it is for                                              |
| -------------- | ------------------------------- | ----------------------------------------------------------- |
| **champion**   | LogBERT-lite transformer (ONNX) | What the detector service runs                              |
| **challenger** | PCA residual (ONNX)             | The runner-up: kept ready and compared against the champion |

DeepLog (LSTM, ONNX) stays registered without an alias.

This card follows the sections of _Model Cards for Model Reporting_ (Mitchell et al., FAT\* 2019). It is logged with every registered version. The numbers come from the pipeline (`task ml:repro`); the full tables are in the [benchmark](results/hdfs-benchmark.md).

## Model details

- **Task:** flag anomalous HDFS **block sessions**: all log lines that mention one data block, from creation to deletion.
- **Input:** the session's sequence of log-template IDs. The templates come from Drain3 (ADR [0003](adr/0003-log-parsing-and-data-format.md)).
- **Output:** an anomaly score, where higher means more anomalous. The detector alerts when `score >= threshold`. The threshold is stored as the `threshold` tag of each registered version.
- **Champion, LogBERT-lite:**
  - A 4-layer transformer (601,494 parameters) learned normal sessions by guessing hidden templates (Guo et al., IJCNN 2021).
  - To score a session, each position is hidden in turn. The score is the number of hidden templates outside the model's top 2 guesses.
  - Threshold: 0.5, which means an alert at the first miss.
  - The file is 2.44 MB of ONNX. It was trained on a free Kaggle GPU (Tesla T4) in 103 s ([details](results/hdfs-logbert.md)).
- **Challenger, the PCA residual:**
  - TF-IDF-weighted template counts are projected onto the 4 main directions of normal sessions.
  - The score is the squared length of what those 4 directions cannot explain (Xu et al., SOSP 2009).
  - The file is 5 KB of ONNX, computed in float64. Threshold: 21.82.
- **Also registered, DeepLog:**
  - An LSTM reads the previous 10 templates and ranks the possible next ones (Du et al., CCS 2017).
  - The score is the worst rank of a template that really came next.
  - The file is 234 KB of ONNX. Threshold: 7.5, which means an alert when the real next template is outside the top 7 guesses.
- **Runs with:** ONNX Runtime, through `logad.runtime.load_detector`, which needs only NumPy and onnxruntime.
- **Checked:** each file gives the same scores as its trained original on all 230,024 validation and test sessions ([parity](results/hdfs-onnx.md)). LogBERT's file was checked on Kaggle and again on the laptop before it was registered (ADR [0013](adr/0013-importing-external-models.md)).
- **Code:** this repository (MIT licence). Decisions: ADR [0004](adr/0004-baseline-models-and-training-protocol.md), [0005](adr/0005-evaluation-protocol.md), [0009](adr/0009-deeplog.md), [0010](adr/0010-onnx-export-and-runtime.md), [0011](adr/0011-model-registry.md), [0012](adr/0012-logbert-lite-on-kaggle.md), [0013](adr/0013-importing-external-models.md).

## Intended use

- **For:** spotting unusual block lifecycles in HDFS logs, in this project's detection platform, where a person reviews each alert.
- **Not for:**
  - Logs of other systems. Their templates differ: retrain on their data first.
  - Taking automatic action (deleting, restarting) without a human decision.
  - Security or intrusion detection. The labels mark failed or unusual block handling, not attacks.

## Training and evaluation data

- **Data:** Loghub HDFS_v1 (CC BY 4.0), with 11,175,629 log lines and 575,061 block sessions. The dataset's authors labelled each block as normal or anomalous.
- **Split by time:** the first 60 % of sessions by start time train, the next 20 % validate, the last 20 % test.

| Split      | Sessions |      Anomalies | Used for                                                 |
| ---------- | -------: | -------------: | -------------------------------------------------------- |
| train      |  345,037 |         11,158 | fitting, on the 333,879 normal sessions only (no labels) |
| validation |  115,012 | 4,000 (3.48 %) | choosing thresholds and the champion                     |
| test       |  115,012 | 1,680 (1.46 %) | measuring once; never used to choose (ADR 0005)          |

## Metrics

Thresholds were chosen for the best F1 on validation and then applied once to the test split. The F1 interval is a 95 % bootstrap.

| Model                       | Val AP     | Val F1 | Test precision | Test recall | Test F1                  | Test AP | False alerts (test) |
| --------------------------- | ---------- | -----: | -------------: | ----------: | ------------------------ | ------: | ------------------: |
| **LogBERT-lite (champion)** | **0.9658** |  0.983 |          0.869 |       0.970 | 0.916 [0.908, 0.925]     |  0.8359 |      246 of 113,332 |
| PCA (challenger)            | 0.9480     |  0.890 |          0.997 |       0.963 | **0.979** [0.974, 0.984] |  0.9713 |        5 of 113,332 |
| DeepLog (no alias)          | 0.9226     |  0.940 |          0.709 |       1.000 | 0.830 [0.819, 0.843]     |  0.8623 |      688 of 113,332 |

**How the champion was chosen.** The rule is the highest **validation** AP among the exported, unsupervised models (ADR [0011](adr/0011-model-registry.md)), and the user chose it on 2026-12-14, before LogBERT existed.

- AP needs no threshold, and has been the development metric since Phase 1.
- On validation, LogBERT is ahead on every count: as few false alerts as PCA (87 against 88) and far fewer missed anomalies (52 against 719).
- **On test, PCA is better:** F1 0.979 against 0.916, and 5 false alerts against 246. The later period has more re-replication, a rare but normal kind of session that LogBERT often flags ([details](results/hdfs-logbert.md)).
- The rule was not changed after seeing the test result, because that would make the test split a second validation split (ADR [0005](adr/0005-evaluation-protocol.md)). A new rule, if wanted, must be argued from validation or from costs such as latency, not from these test numbers.

## Limitations and caveats

- **The data drifts over time.** Anomalies make up 3.48 % of validation sessions but 1.46 % of test sessions. A normal pattern ("written, never deleted") grows from 6 % of normal sessions in training to 58 % in test. A threshold tuned on one period can be wrong for the next, so watch the alert rate in production.
- **The champion flags rare but normal behaviour, more so as it grows.** 208 of LogBERT's 246 test false alerts are re-replication sessions, which make up 0.275 % of normal training sessions but 0.431 % of normal test sessions. It flags 42.6 % of them in test, against 17.7 % in validation ([details](results/hdfs-logbert.md)). DeepLog has the same weakness (688 test false alerts, [details](results/hdfs-deeplog.md)).
- **The champion lets one cut-off session through.** A session that stops after "allocateBlock" and "Receiving block" (in that order) looks finished to it. These are 50 of its 51 missed test anomalies; the challenger catches all 50.
- **The challenger ignores order.** PCA counts templates and cannot see events in the wrong order. It misses 63 of the 1,680 test anomalies (3.7 %); the champion catches 62 of them.
- **The champion is the costliest to run:** 9.7 ms for a median session on one CPU thread, against 0.017 ms for PCA ([latency](results/hdfs-onnx.md)). That is still about 100 sessions per second, 25 times what HDFS_v1 produced.
- **The scores are for whole sessions.** LogBERT hides every position, the end included; PCA counts every template. Scored halfway, a session is not comparable with the threshold. Live scoring has to wait for a session to finish or time out (Phase 5).
- **GPU training is not repeatable bit for bit.** Retraining on Kaggle gives a similar model, not the same file. The registered file and its checks are what count (ADR [0012](adr/0012-logbert-lite-on-kaggle.md)).
- **It depends on the parser.** Another Drain3 setting, or another log format, changes the template IDs. Then the models must be retrained and re-registered.
- **New templates:** LogBERT and DeepLog can never guess a template that was never seen in training, so a session containing one is always an alert. PCA puts such templates into one OOV column.

## Ethical considerations

- The models read template IDs only. IPs, block IDs and paths are masked before the models see anything (ADR 0003). HDFS_v1 holds machine data, not personal data.
- Logs from other systems (such as this project's demo shop) can contain personal data. Services must not log it, and the parser masks variable fields.
- Mistakes have costs. A false alert takes an operator's time; too many teach people to ignore alerts. A missed anomaly can mean a lost or corrupt block going unnoticed. On validation the champion balanced both best. On test it raised 246 false alerts (0.22 % of normal sessions), so watch the alert rate in production and keep the challenger ready to compare.

## How to use

```python
from pathlib import Path
from logad.registry import fetch

model = fetch("champion", Path("data/models/registry/champion"), uri="http://127.0.0.1:5000")
scores = model.detector.score([[1, 2, 3, 4, 5]])  # template IDs of one finished session
alerts = scores >= model.threshold
```

From the command line:

- `task ml:register` registers the exported models and moves the aliases. It needs `task up PROFILES=ml`.
- `task ml:fetch` downloads the champion and prints its version and threshold.
