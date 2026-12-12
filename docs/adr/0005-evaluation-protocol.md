# 5. Evaluation: thresholds from validation, the test split used once

- **Status:** Accepted
- **Date:** 2026-12-12

## Context

A model gives each session a score, but an alert system needs a yes/no decision: "flag every session whose score is at least _T_". The choice of _T_ decides how many alerts people get and how many anomalies are missed.

If _T_ (or anything else) is chosen while looking at the test split, the test numbers stop being an honest estimate: the model has been fitted to them a little. With a chronological split, the test split also behaves differently from validation (1.46 % anomalies against 3.48 %), so a real system would see exactly this kind of shift.

This protocol was written down before the test split was first evaluated.

## Decision

1. **The threshold is the one with the best F1 on the validation split.** F1 weighs precision ("share of alerts that are real") and recall ("share of anomalies caught") equally, and it is what the log-anomaly literature reports.
   - The threshold is placed halfway between the lowest flagged validation score and the next lower one. The validation decisions are the same, and a slightly lower anomaly on test is still caught.
   - A session is flagged when `score >= threshold`.
2. **The threshold is then frozen and applied once to the test split.** Test results are reported as they come out. No model, feature or setting is changed because of them; a later change is a new experiment, with its own validation-only choices, and the old numbers stay in the history.
3. **The report gives**, per model: precision, recall, F1, the confusion matrix, the false-alert rate, and average precision (threshold-free).
   - F1 gets a **95 % bootstrap interval** (1,000 resamples of the test sessions), so a difference between two models can be judged against chance.
   - Each model's **own threshold rule** (PCA's Q-statistic, Isolation Forest's 0.5) is reported next to the tuned one, to show what tuning on labelled validation data buys.
4. **The benchmark page is generated** (`logad evaluate` writes `docs/results/hdfs-benchmark.md` and its figures), so the numbers on the page always come from code, never from copying.

## Consequences

- The test numbers can be lower than validation, and that is expected and reported, not "fixed".
- Choosing by F1 on validation still uses labels. The live system will not have them; Phase 5 will need a threshold rule that works without labels (for example the model's own rule, or a fixed alert budget), and these results show how far each rule is from the tuned one.
- "Test once" is a rule people keep, not something the code can enforce: `logad evaluate` can be re-run (DVC will do so in task 1.7) and gives the same numbers, but only validation results may drive changes.

## Alternatives considered

- **Tune the threshold on test:** gives the best-looking numbers and no honest estimate.
- **Report only average precision:** honest and threshold-free, but it does not say how many alerts a team would get. Both are reported.
- **A fixed alert budget** (for example "at most 0.1 % of sessions flagged"): closer to how operations teams think, and a good candidate for the live detector (Phase 5). For the benchmark, best F1 keeps the results comparable with published work.
- **Threshold exactly at a validation score** (scikit-learn's convention): the same validation result, but any test anomaly scoring a hair lower is missed.
