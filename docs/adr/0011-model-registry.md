# 11. Model registry: one registered detector, champion and challenger aliases, chosen by validation AP

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

Two models are exported to ONNX and pass the parity check (ADR 0010): PCA residual and DeepLog. The detector service (Phase 5) has to know which one to run, with which threshold, without a code change when that changes. The project already runs an MLflow server with a PostgreSQL store (ADR 0006), which includes a model registry.

The choice between the two must follow the evaluation protocol: **only validation results may drive decisions** (ADR 0005). On validation the two models disagree:

| Validation       | PCA        | DeepLog   |
| ---------------- | ---------- | --------- |
| AP               | **0.9480** | 0.9226    |
| F1 (tuned)       | 0.890      | **0.940** |
| False alerts     | **88**     | 509       |
| Anomalies caught | 82 %       | **100 %** |

The test results were already known when this was decided: PCA test F1 0.979, DeepLog 0.830. So the rule must be one that stands without them.

## Decision

1. **One registered model, `hdfs_v1_detector`.** Each distinct ONNX file is a version. A version is found again by the file's SHA-256, so re-registering the same file reuses its version and refreshes its tags.
2. **Each version carries its tags:**
   - the `threshold` chosen on validation, and `alert_rule = score >= threshold`;
   - validation and test metrics (test for information only);
   - the file's checksum, the dataset and the git commit.

   The registration run also stores the ONNX file and the [model card](../model-card.md).

3. **Two aliases:**
   - `champion` is what the service loads, as `models:/hdfs_v1_detector@champion`;
   - `challenger` is the runner-up.

   Services never name a version number.

4. **The champion is the unsupervised exported model with the highest validation AP.** The user chose this rule on 2026-12-14, over validation F1. Reasons:
   - AP has been the development metric since Phase 1 ([hdfs-baselines.md](../results/hdfs-baselines.md)).
   - AP judges the ranking at every threshold. The live system has no labels, so its threshold will need adjusting there (Phase 5), and a model that ranks well everywhere is the safer start.
   - The AP leader also raises 5.8× fewer false alerts on validation.

   Under this rule PCA is the champion and DeepLog the challenger. **Ranked by validation F1, DeepLog would have been the champion**; this is stated in the model card, too. The test results agree with the AP rule, but they are not the reason for it.

5. **Registration is a command, not a pipeline stage.** `task ml:register` refuses files whose parity check did not pass. It changes the state of a server, so it is not part of `dvc repro`, which only makes files.
6. **Fetching:** `logad.registry.fetch(alias)` downloads the version, checks its SHA-256 against the registry, and loads it with `logad.runtime.load_detector`. The file's own metadata says which runtime to use.

7. **Imported models (amended in task 2.7).** ONNX files are found in the export's folder and then in the LogBERT import's folder (ADR 0013). Every file needs its own proof of the ONNX check: a passed entry in the export's parity report, or an `import.json` beside it whose recorded SHA-256 is that file's. A file swapped or edited after its check is refused. Each version is also tagged with where it was trained (`trained_on`: `CPU`, or `GPU (<name>)` for an import).

## Consequences

- Promoting a model means moving an alias (re-run `task ml:register` after a better model passes validation). The service code does not change.
- The threshold travels with the version, so a service cannot pair a model with another model's threshold.
- Tests use MLflow's file store, which supports the registry. The project's server uses PostgreSQL. Both are driven through the same client API.
- Old versions stay in the registry: the history of what was registered is kept, and any version can be loaded by number for comparison.
- MLflow's older "stages" (Staging/Production) are not used: MLflow 2.9 deprecated them in favour of aliases.

## Alternatives considered

- **One registered model per model type** (`hdfs_v1_pca`, `hdfs_v1_deeplog`): champion and challenger would then live in different models, so "which one runs" would need a setting outside the registry.
- **Choose by validation F1:** picks DeepLog, with 5.8× more false alerts. Rejected by the user in favour of AP (see above).
- **Choose by test F1:** breaks the protocol. The test split would become a second validation split, and its numbers would stop being an honest estimate.
- **Register in the DVC pipeline:** every `dvc repro` would then talk to a server, and fail when it is down. Registering is a deliberate step.
