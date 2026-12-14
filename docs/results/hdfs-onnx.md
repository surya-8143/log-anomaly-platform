# HDFS_v1: ONNX export, parity and latency

The detector service will run models with ONNX Runtime, not with the frameworks they were trained in (ADR [0010](../adr/0010-onnx-export-and-runtime.md)). This page shows that the exported files give the same answers, and how fast they are.

Reproduce (from the repo root):

- `task ml:repro` exports both models in the `export_onnx` stage and checks parity.
- `task ml:export` runs only the export.
- `task ml:bench` measures latency.

## What is exported

| Model        | From                  | ONNX file      | Size: original → ONNX | What goes in                                      |
| ------------ | --------------------- | -------------- | --------------------- | ------------------------------------------------- |
| PCA residual | `pca.joblib` (pickle) | `pca.onnx`     | 7.9 KB → 5.1 KB       | event counts per session (50 templates + OOV)     |
| DeepLog      | `deeplog.pt`          | `deeplog.onnx` | 228 KB → 234 KB       | windows of 10 template tokens, any number at once |

Both files are in `ml/data/models/hdfs_v1_onnx/`. Each one carries what is needed to use it, in `logad.*` metadata: vocabulary or feature names, window, and the model's own threshold. `logad.runtime` loads them with only NumPy and onnxruntime.

## Parity: the same answers

Checked on every validation and test session (230,024). The results are in `ml/reports/hdfs_v1/onnx_parity.json`, and the pipeline stops if a check fails.

| Model        | Compared                                   | Largest difference          | Allowed       | Decisions that changed |
| ------------ | ------------------------------------------ | --------------------------- | ------------- | ---------------------- |
| PCA residual | 230,024 session scores (float64)           | 4.1e-16 relative (9.1e-13)  | 1e-9 relative | 0 alerts               |
| DeepLog      | 57,090 windows of 2,458 distinct sequences | 3.3e-6 in a logit (float32) | 1e-4          | 0 session scores       |

PCA's difference is rounding error at float64 precision. DeepLog's comes from float32 arithmetic done in a different order; it is far too small to swap two guesses, so every rank, and so every score, is identical. The runtime's own counting of templates also reproduces `features.parquet` exactly.

## Latency

**Setup:**

- The laptop: i5-1235U, on mains power, Windows 11.
- One thread for each framework.
- PyTorch 2.15, scikit-learn 1.10, ONNX Runtime 1.32.
- Real validation sessions; the median session has 19 lines, so 20 windows with the end token.
- Only the model call is timed. The windowing and ranking around it are the same NumPy code for both.
- Times are the median (p50) and 95th percentile (p95) in milliseconds, over 2,000 calls (200 for batches) after 50 warm-up calls.

| Model   | Call                        | Original p50 / p95 | ONNX Runtime p50 / p95 | Speed-up | ONNX per item |
| ------- | --------------------------- | -----------------: | ---------------------: | -------: | ------------: |
| DeepLog | one window (a new log line) |       0.673 / 1.17 |          0.209 / 0.347 |     3.2× |        209 µs |
| DeepLog | one session (20 windows)    |        2.79 / 3.82 |            1.23 / 2.28 |     2.3× |         62 µs |
| DeepLog | batch of 1,024 windows      |         83.1 / 102 |            55.5 / 63.5 |     1.5× |         54 µs |
| PCA     | one session                 |      0.453 / 0.893 |        0.0457 / 0.0736 |     9.9× |         46 µs |
| PCA     | batch of 1,024 sessions     |        1.66 / 2.53 |          0.386 / 0.602 |     4.3× |        0.4 µs |

The original is PyTorch for DeepLog and scikit-learn for PCA. The two models that are not exported were timed with scikit-learn only:

| Model                         | Call                    | scikit-learn p50 / p95 | Per session |
| ----------------------------- | ----------------------- | ---------------------: | ----------: |
| Isolation Forest              | one session             |            39.2 / 51.1 |     39.2 ms |
| Isolation Forest              | batch of 1,024 sessions |              120 / 141 |      117 µs |
| Logistic regression reference | one session             |            1.07 / 1.84 |     1.07 ms |
| Logistic regression reference | batch of 1,024 sessions |            2.55 / 3.81 |      2.5 µs |

Exact numbers are in `ml/reports/hdfs_v1/latency.json`.

**These numbers are from a re-run in task 2.6**, which added the two scikit-learn models. Other software was using about a fifth of the CPU at the time. Every call took about twice as long as in the first run in task 2.2: for example 0.094 ms for one DeepLog window with ONNX Runtime, and 0.018 ms for one PCA session. A second run a few minutes later agreed with this one within about 15 %. Every speed-up kept its direction and rough size, so the conclusions below hold; the absolute times depend on what else the machine is doing.

What to read from it:

- **The win is a fixed cost per call.** The gap is largest for single calls and shrinks as batches grow (1.5× for DeepLog at 1,024 windows). So ONNX Runtime does not compute faster. It spends less time around each call: input checks and Python-side dispatch of each operation.
- **A streaming detector scores one window per new line.** That is exactly where ONNX Runtime is 3.2× faster: about 4,800 lines per second on one thread in this run, against about 1,500 for PyTorch (about 10,000 and 3,000 on the quieter machine of the first run).
- **PCA is cheap either way.** At about 46 µs per session (18 µs in the first run), the cost of scoring is negligible next to parsing the log line.
- **Isolation Forest is the slowest to score:** 39 ms for one session, because scikit-learn walks its 300 trees one after another on every call. It is neither exported nor deployed.
- **Size matters as much as speed.** The services need onnxruntime (49 MB installed), not PyTorch (519 MB) or scikit-learn with SciPy (133 MB).
