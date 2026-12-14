# 10. Serve models as ONNX, checked against the originals in the pipeline

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

The detector service (Phase 5) has to score sessions as logs stream in, on a free-tier node with little memory, next to other services. Training needs PyTorch (519 MB installed) and scikit-learn with SciPy (about 130 MB). Shipping these in every service image wastes memory and slows startup. CLAUDE.md therefore says: services use ONNX Runtime only.

ONNX is a file format that describes a model as a graph of standard operations. ONNX Runtime (49 MB installed) executes such graphs. But an export can silently change a model: a different operator, padding or numeric type. The exported file must give the same answers as the trained model, and this must be checked on every export, not once by hand.

## Decision

1. **Export the two models a service could run:**
   - **DeepLog:** with PyTorch's exporter (`torch.onnx.export`, the `torch.export`-based path, which needs `onnxscript`). The graph uses ONNX's own `LSTM` operator, and the number of windows per call is free.
   - **PCA residual:** the graph is written by hand with `onnx.helper`. The score is only weight → centre → project → subtract → squared length. The graph works in **float64**, like the NumPy code, so scores agree to rounding error.
   - Isolation Forest is not exported (test F1 0.207, and it would need another package, skl2onnx). The logistic regression is a reference that is never deployed.
2. **Each file is self-contained.** The exporter's per-node debug data is removed: stack traces with this machine's file paths, which would leak the local folder layout and make the bytes differ between machines. In its place go `logad.*` metadata entries:
   - DeepLog: vocabulary, window, end token, g and the model's own threshold.
   - PCA: feature names and the Q-statistic threshold.

   `logad.runtime` reads them, so a model and its settings cannot drift apart.

3. **A parity gate in the pipeline.** The DVC stage `export_onnx` runs both versions on every validation and test session. If they disagree, the stage fails, after writing `ml/reports/hdfs_v1/onnx_parity.json` (a DVC metrics file). A model passes when:
   - DeepLog: no logit differs by more than 1e-4, and **no session score differs**.
   - PCA: no score differs by more than 1e-9 relative, and no alert differs. The runtime's own counting must also reproduce `features.parquet` exactly.
4. **A serving module without the training stack.** `logad.runtime` (NumPy and onnxruntime) and `logad.sequences` (NumPy) contain everything needed to score. They share the windowing and ranking code with training, so both rank the same way. `onnxruntime` is a main dependency of `logad`. `onnx` and `onnxscript` are in the `train` extra with PyTorch.
5. **Latency is measured, not assumed.** `task ml:bench` times the original against ONNX Runtime on real sessions, with one thread each, and writes `ml/reports/hdfs_v1/latency.json`. It stays outside DVC, because timings vary from run to run.

## Consequences

- The first export passed on all 230,024 validation and test sessions:
  - PCA: largest relative difference 4e-16.
  - DeepLog: largest logit difference 3.3e-6, and no score changed.
  - Exports are byte-identical between runs.
  - Details: [hdfs-onnx.md](../results/hdfs-onnx.md).
- **ONNX Runtime is faster where a service needs it:**
  - 3.4× for DeepLog on one window (one new log line);
  - about 10× for PCA on one session.

  For batches of 1,024 the gap shrinks (1.2× for DeepLog), because the arithmetic dominates there, not the per-call overhead.

- A service image needs onnxruntime and NumPy, not PyTorch, scikit-learn or SciPy: about 49 MB instead of about 650 MB of libraries.
- An ONNX file built for one opset needs an ONNX Runtime that supports it. Files use opset 20, which ONNX Runtime 1.32 runs.
- The PCA graph is hand-written. A change to `PCAResidual.score` must be mirrored in `pca_graph`; the parity gate fails until it is.

## Alternatives considered

- **Serve with PyTorch / scikit-learn directly:** no export risk, but large images, and slower per call (see above).
- **TorchScript (the older exporter path):** deprecated in favour of `torch.export`.
- **skl2onnx for PCA:** another dependency, and it would convert scikit-learn's `PCA`, not our residual score. The hand-built graph is a few lines and exactly our formula.
- **Check parity once in a notebook:** it would not catch a later change. The gate runs on every export.
- **Rank inside the ONNX graph:** possible, but the NumPy ranking is shared with training, so both versions rank the same way by construction.
