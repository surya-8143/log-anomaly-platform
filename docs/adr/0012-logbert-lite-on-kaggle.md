# 12. LogBERT-lite: a masked-template transformer, trained on Kaggle's free GPU

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

DeepLog (ADR 0009) reads the 10 templates _before_ a position and guesses the next one. A transformer can read the **whole session in both directions** at once. LogBERT (Guo, Yuan & Wu, IJCNN 2021) applies BERT's idea to logs: hide some templates and learn to fill them in. A session whose hidden templates the model cannot guess is unusual.

Constraints:

- **No CUDA GPU on the laptop.** A transformer of useful size trains slowly on its CPU.
- **$0.** Kaggle Notebooks give about 30 GPU hours a week for free (NVIDIA T4) once the account has a verified phone number. Colab's free tier is a fallback.
- **The test split is used once, on the laptop** (ADR 0005). Nothing on Kaggle may measure on it.
- **Services use ONNX Runtime only** (ADR 0010), so the model must export cleanly.

## Decision

**The model is a small pre-norm transformer encoder** with about 0.6 million parameters:

- 4 layers, width 128, 4 attention heads, a feed-forward width of 256;
- learned positions for up to 512 tokens (the longest HDFS session has 299 templates);
- one output per position: a score for every template, and for the end token.

Attention is written out as matrix products and a softmax rather than taken from `nn.MultiheadAttention`. The ONNX export is then a plain graph of standard operators, and the code shows what attention does.

**Training: masked template prediction** on normal training sessions only.

- In each session, about 30 % of the templates are replaced by a MASK token, at least one. The loss counts only the hidden positions.
- A session ends with the same end token as DeepLog's, so a cut-off session leaves an unexplained gap too.
- The 333,879 normal training sessions are only 13,578 distinct sequences. Each epoch draws 65,536 of them, each as often as it occurs, for 20 epochs.
- Batches group sessions of similar length (within chunks of 32 batches), so little work is spent on padding.
- AdamW at 0.001 with a 5 % warm-up and a cosine decay; gradients clipped at 1.0; seeded.

**Scoring: count the misses.** Each position of a session is hidden once in turn, and the hidden template is ranked among the model's guesses (the same ranking code as DeepLog's). The score is **how many hidden templates were outside the top g guesses**. A template never seen in normal training is always a miss.

- **g is chosen on validation** from (1, 2, 3, 5, 7, 9), by average precision.
- **Hiding every position, not a random 30 %** (the paper's way), makes the score deterministic. HDFS validation and test hold only 2,458 distinct sequences and 57,090 positions, so this is cheap.
- **Scoring runs on the CPU** even after GPU training. There PyTorch and ONNX Runtime agree, so the scores that are evaluated are the scores the exported model gives.

**Left out of the paper ("lite"):** LogBERT's second objective, a hypersphere around normal sessions, and its special summary token. Masked template prediction is the core idea; the extra objective can be added later if validation says it helps.

**The Kaggle workflow:**

1. `task ml:kaggle-bundle` writes `ml/data/kaggle/hdfs_v1_sessions.parquet`: session ID, split, template IDs and label (9.5 MB). **The test labels are removed** (null). Kaggle can score the test sessions but cannot measure on them, so ADR 0005 holds by construction.
2. The user uploads it as a **private** Kaggle Dataset.
3. The notebook `ml/notebooks/kaggle_logbert.ipynb` installs `logad` from the public GitHub repo. Kaggle's PyTorch, with GPU support, is kept; only `onnx` and `onnxscript` are added for the export. _Amended in task 2.7:_ the install uses uv, not pip. drain3 pins `cachetools==4.2.1` and mlflow-skinny needs 5 or newer, so pip refuses `logad`. The repo overrides that pin with a uv setting (`tool.uv.override-dependencies`), which pip cannot apply. So the notebook installs uv with pip, and uv installs `logad` with the same override. A test checks that the notebook's override and extras match the repo's.
4. `logbert.run` trains, scores, exports `logbert.onnx`, checks it against PyTorch on every hidden position (as in ADR 0010), and writes `metrics.json`.
5. Everything is zipped into `logbert_output.zip` for download. Task 2.5 imports it on the laptop.

The notebook's logic lives in the package (`logad.logbert`, `logad.kaggle`), where it is tested; the notebook only calls it. A **path switch** (`logad.kaggle.where`) finds the sessions file on Kaggle (`/kaggle/input`, any dataset name), Colab (`/content`) or in this repo. A test runs the whole notebook locally with a tiny model.

_Amended in task 2.7:_ the notebook trains in a **new Python process** (`python -m logad kaggle-train`), and its kernel never imports `logad` or PyTorch. Kaggle's kernel imports an older NumPy when it starts. The install then replaces NumPy on disk, and the next import in the kernel mixed the two versions (`cannot import name '_slice'`), even right after a factory reset. A new process loads only the new versions. Its log is copied into the notebook line by line, and a failure stops the notebook with the process's own error. Tests check that the kernel imports none of it and that a failure is shown.

**A first check on the laptop CPU** used a much smaller model (width 64, 2 layers, 3 epochs of 16,384 sessions). It trained in 49 s and scored in 12 s. It reached validation AP 0.839 at g = 5 (by g: 1: 0.48, 2: 0.60, 3: 0.77, 5: 0.84, 7: 0.77, 9: 0.76). The ONNX check passed: largest logit difference 4.3e-6, no score different. This only shows that the method works; the default model has about 6 times as many parameters and sees about 27 times as many sessions.

## Consequences

- **The run happens outside DVC.** The zip is the artifact: task 2.5 records its SHA-256 and logs it to MLflow. `metrics.json` records the GPU, the PyTorch and Python versions, and the Git commit of `logad` that was installed.
- **GPU training is not bit-for-bit reproducible.** Training is seeded, but GPU kernels may round differently. On a CPU, a re-run gives the same model (tested).
- **The notebook installs from `main`**, so it runs the code of the last merged PR.
- **Kaggle's image decides the Python version.** `logad` needs 3.12 or newer; the notebook checks first and says so. If Kaggle's Python were older, Colab is the fallback. In task 2.7 Kaggle ran Python 3.13 while the repo uses 3.12, so CI also runs the `ml` tests on 3.13 (job `test-py313`).
- **The model is slower to score than DeepLog:** a session of n templates needs n model inputs of length n. Task 2.6 measures it.

## Alternatives considered

- **Train on the laptop CPU.** Possible for a small model (the check above), but the default model would take hours. The plan also asks for a GPU workflow.
- **`nn.TransformerEncoder`.** Less code, but in eval mode PyTorch switches to a fused fast path. Writing attention out keeps training and export on the same, simple code.
- **The full LogBERT (hypersphere objective, summary token).** More to tune and explain; left for later.
- **Random masking at scoring time, as in the paper.** The score of a session would change from run to run, and ONNX parity could only be checked statistically.
- **Upload with test labels and ignore them.** It works only by discipline; removing them makes measuring on test on Kaggle impossible.
