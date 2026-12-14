# 13. Importing a model trained elsewhere: check it, label it locally, log it once

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

LogBERT-lite trains on Kaggle's GPU (ADR 0012). Its output, `logbert_output.zip`, comes back to the laptop by hand. It holds the model (PyTorch and ONNX), the settings, `metrics.json` and the validation and test scores. It has no labels: the test labels never left the laptop.

Everything else in the pipeline is produced by DVC stages on this machine. This zip is not. Something has to decide whether to trust it, and turn it into the same shape as every other training stage's output.

Constraints:

- **The test split is measured once per model** (ADR 0005). No test number may be computed for a model that is not the final one.
- **MLflow** (ADR 0006) should show the Kaggle run like any other: settings, training curve, validation metrics, files.
- **`task ml:repro` must keep working** before any zip exists.

## Decision

**`task ml:import-external`** (`logad import-external`) imports the zip. It checks the zip before trusting it.

1. **Unpack by name.** The zip must hold exactly the six files the notebook writes. Each is read by its fixed name and written into the model folder; a path stored inside the zip is never used, so a zip cannot write anywhere else. Files over 256 MB are refused.
2. **Check against the local data.** Every check that fails stops the import with a message that names it:
   - the notebook's own ONNX check passed (`metrics.json`);
   - the scored sessions are exactly the local validation and test sessions, each in the same split;
   - **ONNX Runtime on the laptop re-scores every distinct sequence** and must give every session the notebook's score;
   - the validation AP computed from the local labels equals the one the notebook reported.
3. **Label locally.** The scores are joined with the local labels, test included, and validated with the same schema as every training stage's scores (`SCORES`).
4. **Stage, then swap.** The files are unpacked into a staging folder and moved into `data/models/hdfs_v1_logbert/` only after every check passed. A refused zip leaves an earlier import untouched. `import.json` records the zip's and the ONNX file's SHA-256 and the checks.

**No test metric is computed on import.** The test split is measured once, by `evaluate`.

**MLflow: one run per zip.** The run goes to its own experiment, `hdfs_v1_external`:

- settings as parameters;
- validation metrics, the AP for each g, timings, sizes and the ONNX check;
- the training loss per epoch, as a curve;
- tags: where it was trained (GPU, PyTorch and Python versions, the `logad` commit pip installed), the zip's SHA-256 and the local commit;
- the six files and `import.json` as artifacts.

Importing the same zip again finds its run by the zip's SHA-256 and does not log a duplicate. This is the same idea as the registry's versions (ADR 0011).

If MLflow is not running, the local import still happens and the command exits with an error saying how to log it later. `--no-track` imports without MLflow.

**DVC comes with the real zip.** A stage whose dependency is a missing file makes `dvc repro` fail, so the import stays outside the DVC graph until the user's Kaggle zip exists. Then task 2.6 adds an `import_logbert` stage with the zip as its dependency and adds LogBERT to `evaluate`. That evaluation is LogBERT's one and only test measurement.

## Consequences

- **A zip from another sessions file, a tampered score or a broken export is caught** before it reaches the benchmark. The cost is one ONNX Runtime pass over the 2,458 distinct validation and test sequences. The whole import of a small trial model took 26 s on the laptop; the default model is larger, so expect longer.
- **Kaggle's scores and the scores the served ONNX model gives are equal by construction:** the import proves it for every session.
- **The zip is the reproducibility boundary.** GPU training is not repeated locally. Its SHA-256 ties the MLflow run, `import.json` and, from task 2.6, `dvc.lock` to the exact file.
- MLflow gains a second experiment. Evaluations stay in `hdfs_v1`; imported training runs go to `hdfs_v1_external`.

## Alternatives considered

- **Trust the zip as it is.** A wrong upload file or a broken export would only show up as odd benchmark numbers, if at all.
- **Ignore the notebook's scores and only re-score locally.** The result is the same scores, but a mismatch would go unnoticed; comparing the two is what proves the zip, the local data and the ONNX file agree.
- **Log the import into the `hdfs_v1` experiment.** That experiment holds one run per evaluation; mixing training imports into it makes both harder to read.
- **Add the DVC stage now.** `task ml:repro` would fail until the first Kaggle run.
