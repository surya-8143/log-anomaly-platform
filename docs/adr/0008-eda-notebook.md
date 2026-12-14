# 8. EDA notebook: logic in a module, outputs committed, run in CI

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

Phase 1 ends with an exploratory notebook (`ml/notebooks/01-hdfs-eda.ipynb`): template frequency, session lengths, anomaly ratio. Notebooks have three common problems:

1. Their code is hard to test and review.
2. They break silently when the code they import changes.
3. Their outputs either go stale or make noisy diffs.

The notebook should also be readable on GitHub without running anything: reviewers and interviewers will not have the 1.5 GB dataset.

## Decision

1. **Calculations live in `logad.eda`**, with unit tests on small hand-made tables. The notebook loads data, calls those functions, draws charts and explains them.
2. **Outputs are committed.** GitHub then shows the charts and tables. `task ml:eda` (`ml/scripts/run_notebook.py`) re-runs the notebook on the pipeline's data and saves it:
   - No timing metadata, and LF line endings, so the file changes only when an output does (two runs give identical bytes).
   - Charts use the light theme and colours of `logad.plots`, and stay under the 500 KB file limit of the pre-commit hook.
3. **CI runs the notebook** (`ml/tests/test_notebook.py`) on a pipeline run over the tiny fixture. The numbers mean nothing at that size, but every cell has to run. The notebook finds its data through `LOGAD_ML_DIR`.
4. **Jupyter's working files stay in the project.** Task points the Jupyter and IPython folders at `.cache/` (Taskfile `env`), and `.env` does the same for VS Code.

## Consequences

- A change to `logad` that breaks the notebook fails CI.
- The committed outputs can still go stale when the data or models change: re-run `task ml:eda` after `task ml:repro`. They are not checked against the data in CI, because CI has no dataset.
- The notebook needs `ipykernel`, `nbclient` and `nbformat` (dev dependencies, 12.6 MB with their dependencies).

## Alternatives considered

- **Strip outputs (nbstripout):** clean diffs, but GitHub would show only code, and nobody could see the analysis without the dataset.
- **Jupytext (notebook kept as a .py file):** good diffs, but still no outputs on GitHub, and one more tool.
- **papermill:** parameterised runs, but more than this needs. `nbclient` is the library papermill itself uses to run notebooks.
- **A static report (Markdown + PNG, like the benchmark):** clean, but loses the interactive exploration a notebook gives when you open it.
