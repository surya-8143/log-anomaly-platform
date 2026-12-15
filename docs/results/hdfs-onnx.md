# HDFS_v1: ONNX export, parity and latency

The detector service will run models with ONNX Runtime, not with the frameworks they were trained in (ADR [0010](../adr/0010-onnx-export-and-runtime.md)). This page shows that the exported files give the same answers, and how fast they are.

Reproduce (from the repo root):

- `task ml:repro` exports PCA and DeepLog in the `export_onnx` stage and checks parity.
- `task ml:export` runs only that export.
- LogBERT-lite is exported and checked in the Kaggle notebook, and checked again on the laptop by `task ml:import-external` ([hdfs-logbert.md](hdfs-logbert.md)).
- `task ml:bench` measures latency.

## What is exported

| Model        | From                  | ONNX file      | Size: original → ONNX | What goes in                                              |
| ------------ | --------------------- | -------------- | --------------------- | --------------------------------------------------------- |
| PCA residual | `pca.joblib` (pickle) | `pca.onnx`     | 7.9 KB → 5.1 KB       | event counts per session (50 templates + OOV)             |
| DeepLog      | `deeplog.pt`          | `deeplog.onnx` | 228 KB → 234 KB       | windows of 10 template tokens, any number at once         |
| LogBERT-lite | `logbert.pt`          | `logbert.onnx` | 2.42 MB → 2.44 MB     | sessions with one hidden position each (up to 512 tokens) |

PCA and DeepLog are in `ml/data/models/hdfs_v1_onnx/`, LogBERT-lite in `ml/data/models/hdfs_v1_logbert/`. Each one carries what is needed to use it, in `logad.*` metadata: vocabulary or feature names, window, and the model's own threshold. `logad.runtime` loads them with only NumPy and onnxruntime.

## Parity: the same answers

Checked on every validation and test session (230,024). The results are in `ml/reports/hdfs_v1/onnx_parity.json`, and the pipeline stops if a check fails.

| Model        | Compared                                   | Largest difference          | Allowed       | Decisions that changed |
| ------------ | ------------------------------------------ | --------------------------- | ------------- | ---------------------- |
| PCA residual | 230,024 session scores (float64)           | 4.1e-16 relative (9.1e-13)  | 1e-9 relative | 0 alerts               |
| DeepLog      | 57,090 windows of 2,458 distinct sequences | 3.3e-6 in a logit (float32) | 1e-4          | 0 session scores       |
| LogBERT-lite | 57,090 hidden positions of the same 2,458  | 1.8e-5 in a logit (float32) | 1e-4          | 0 session scores       |

LogBERT's check ran on Kaggle, where PyTorch computed on the GPU. On the laptop, the import then re-scored every distinct sequence with ONNX Runtime and got Kaggle's score for each one.

PCA's difference is rounding error at float64 precision. DeepLog's comes from float32 arithmetic done in a different order; it is far too small to swap two guesses, so every rank, and so every score, is identical. The runtime's own counting of templates also reproduces `features.parquet` exactly.

## Latency

**Setup:**

- The laptop: i5-1235U, on mains power, Windows 11.
- One thread for each framework.
- PyTorch 2.15, scikit-learn 1.10, ONNX Runtime 1.32.
- Real validation sessions; the median session has 19 lines, so 20 windows with the end token.
- Only the model call is timed. The windowing and ranking around it are the same NumPy code for both.
- Times are the median (p50) and 95th percentile (p95) in milliseconds, over 2,000 calls (200 for batches) after 50 warm-up calls.

| Model        | Call                           | Original p50 / p95 | ONNX Runtime p50 / p95 | Speed-up | ONNX per item |
| ------------ | ------------------------------ | -----------------: | ---------------------: | -------: | ------------: |
| DeepLog      | one window (a new log line)    |      0.290 / 0.655 |          0.106 / 0.261 |     2.7× |        106 µs |
| DeepLog      | one session (20 windows)       |       0.842 / 1.73 |          0.493 / 0.875 |     1.7× |         25 µs |
| DeepLog      | batch of 1,024 windows         |        31.6 / 43.5 |            26.4 / 35.0 |     1.2× |         26 µs |
| PCA          | one session                    |      0.181 / 0.336 |        0.0172 / 0.0184 |    10.5× |         17 µs |
| PCA          | batch of 1,024 sessions        |       0.854 / 1.91 |          0.231 / 0.458 |     3.7× |        0.2 µs |
| LogBERT-lite | one session (20 hidden inputs) |        12.0 / 18.6 |            9.67 / 14.7 |     1.2× |        484 µs |

The original is PyTorch for DeepLog and LogBERT-lite, and scikit-learn for PCA. The two models that are not exported were timed with scikit-learn only:

| Model                         | Call                    | scikit-learn p50 / p95 | Per session |
| ----------------------------- | ----------------------- | ---------------------: | ----------: |
| Isolation Forest              | one session             |            20.2 / 31.3 |     20.2 ms |
| Isolation Forest              | batch of 1,024 sessions |            80.1 / 93.8 |       78 µs |
| Logistic regression reference | one session             |           0.495 / 1.33 |     0.50 ms |
| Logistic regression reference | batch of 1,024 sessions |            1.41 / 2.20 |      1.4 µs |

Exact numbers are in `ml/reports/hdfs_v1/latency.json`.

**These numbers are from a re-run in task 2.7**, which added LogBERT-lite. All models were timed in the same run. Other software was using about a fifth of the CPU, as during task 2.6's run, yet every call was 2 to 2.5 times faster than in that run, and close to the first run in task 2.2. A laptop's timings also depend on its power and heat state. Every speed-up kept its direction and rough size across the three runs, so the conclusions below hold; the absolute times are this machine's on that afternoon.

What to read from it:

- **The win is a fixed cost per call.** The gap is largest for single calls and shrinks as batches grow (1.2× for DeepLog at 1,024 windows). So ONNX Runtime does not compute faster. It spends less time around each call: input checks and Python-side dispatch of each operation.
- **A streaming detector scores one window per new line.** That is exactly where ONNX Runtime is 2.7× faster: about 9,400 lines per second on one thread, against about 3,400 for PyTorch.
- **PCA is cheap either way.** At about 17 µs per session, the cost of scoring is negligible next to parsing the log line.
- **LogBERT-lite is the costliest exported model:** 9.7 ms for a median session. It hides each of the session's 20 positions in turn, so one session is 20 inputs of 20 tokens, and the work grows with the square of the length. ONNX Runtime saves little here (1.2×), because the time goes into the arithmetic, not into the overhead around a call. About 100 sessions per second on one thread is still 25 times what HDFS_v1 produced (about 4 new sessions per second).
- **Isolation Forest is the slowest to score:** 20 ms for one session, because scikit-learn walks its 300 trees one after another on every call. It is neither exported nor deployed.
- **Size matters as much as speed.** The services need onnxruntime (49 MB installed), not PyTorch (519 MB) or scikit-learn with SciPy (133 MB).
