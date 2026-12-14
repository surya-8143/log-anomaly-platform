# Model card: HDFS_v1 block-session anomaly detector

The registered model `hdfs_v1_detector` in MLflow has two aliases:

| Alias          | Model               | What it is for                                              |
| -------------- | ------------------- | ----------------------------------------------------------- |
| **champion**   | PCA residual (ONNX) | What the detector service runs                              |
| **challenger** | DeepLog LSTM (ONNX) | The runner-up: kept ready and compared against the champion |

This card follows the sections of _Model Cards for Model Reporting_ (Mitchell et al., FAT\* 2019). It is logged with every registered version. The numbers come from the pipeline (`task ml:repro`); the full tables are in the [benchmark](results/hdfs-benchmark.md).

## Model details

- **Task:** flag anomalous HDFS **block sessions**: all log lines that mention one data block, from creation to deletion.
- **Input:** the session's sequence of log-template IDs. The templates come from Drain3 (ADR [0003](adr/0003-log-parsing-and-data-format.md)).
- **Output:** an anomaly score, where higher means more anomalous. The detector alerts when `score >= threshold`. The threshold is stored as the `threshold` tag of each registered version.
- **Champion, the PCA residual:**
  - TF-IDF-weighted template counts are projected onto the 4 main directions of normal sessions.
  - The score is the squared length of what those 4 directions cannot explain (Xu et al., SOSP 2009).
  - The file is 5 KB of ONNX, computed in float64. Threshold: 21.82.
- **Challenger, DeepLog:**
  - An LSTM reads the previous 10 templates and ranks the possible next ones (Du et al., CCS 2017).
  - The score is the worst rank of a template that really came next.
  - The file is 234 KB of ONNX. Threshold: 7.5, which means an alert when the real next template is outside the top 7 guesses.
- **Runs with:** ONNX Runtime, through `logad.runtime.load_detector`, which needs only NumPy and onnxruntime.
- **Checked:** both files give the same scores as the trained originals on all 230,024 validation and test sessions ([parity](results/hdfs-onnx.md)).
- **Code:** this repository (MIT licence). Decisions: ADR [0004](adr/0004-baseline-models-and-training-protocol.md), [0005](adr/0005-evaluation-protocol.md), [0009](adr/0009-deeplog.md), [0010](adr/0010-onnx-export-and-runtime.md), [0011](adr/0011-model-registry.md).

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

| Model                | Val AP     | Val F1 | Test precision | Test recall | Test F1                  | Test AP | False alerts (test) |
| -------------------- | ---------- | -----: | -------------: | ----------: | ------------------------ | ------: | ------------------: |
| **PCA (champion)**   | **0.9480** |  0.890 |          0.997 |       0.963 | **0.979** [0.974, 0.984] |  0.9713 |        5 of 113,332 |
| DeepLog (challenger) | 0.9226     |  0.940 |          0.709 |       1.000 | 0.830 [0.819, 0.843]     |  0.8623 |      688 of 113,332 |

**How the champion was chosen.** The rule is the highest **validation** AP among the exported, unsupervised models (ADR [0011](adr/0011-model-registry.md)), and the user chose it on 2026-12-14.

- AP needs no threshold, and has been the development metric since Phase 1.
- Ranked by validation F1 at the tuned threshold instead, DeepLog would be the champion (0.940 against 0.890).
- The test split agrees with the AP rule, but it was not used to choose.

## Limitations and caveats

- **The data drifts over time.** Anomalies make up 3.48 % of validation sessions but 1.46 % of test sessions. A normal pattern ("written, never deleted") grows from 6 % of normal sessions in training to 58 % in test. A threshold tuned on one period can be wrong for the next, so watch the alert rate in production.
- **The champion ignores order.** PCA counts templates and cannot see events in the wrong order. It misses 63 of the 1,680 test anomalies (3.7 %); the challenger catches all of them.
- **The challenger flags rare but normal behaviour.** Most of DeepLog's 688 test false alerts are re-replication steps that are rare in training ([details](results/hdfs-deeplog.md)).
- **The PCA score is for whole sessions.** It scores a finished block lifecycle. Scored halfway, a session has fewer events, and its score is not comparable with the threshold. Live scoring has to wait for a session to finish or time out (Phase 5).
- **It depends on the parser.** Another Drain3 setting, or another log format, changes the template IDs. Then the models must be retrained and re-registered.
- **New templates:** PCA puts templates never seen in training into one OOV column. DeepLog ranks them as worse than any guess, so they are always alerts.

## Ethical considerations

- The models read template IDs only. IPs, block IDs and paths are masked before the models see anything (ADR 0003). HDFS_v1 holds machine data, not personal data.
- Logs from other systems (such as this project's demo shop) can contain personal data. Services must not log it, and the parser masks variable fields.
- Mistakes have costs. A false alert takes an operator's time; too many teach people to ignore alerts. A missed anomaly can mean a lost or corrupt block going unnoticed. The champion was chosen with both in mind: it has 5.8× fewer false alerts than the challenger on validation.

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
