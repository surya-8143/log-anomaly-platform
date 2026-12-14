# Train LogBERT-lite on Kaggle's free GPU

These are your steps for task 2.4. Claude does not touch your Kaggle account or password. Why the work runs this way is explained in [ADR 0012](../adr/0012-logbert-lite-on-kaggle.md).

**Cost:** $0. One run uses well under one of the roughly 30 free GPU hours Kaggle gives each week.

**Before you start:** the notebook installs `logad` from the `main` branch on GitHub, so the LogBERT pull request must be merged first.

## 1. Make the file to upload (laptop)

```powershell
task ml:kaggle-bundle
```

This writes `ml/data/kaggle/hdfs_v1_sessions.parquet` (about 9.5 MB). The command prints how many sessions are labelled in each split; test must show **0**. Test labels never leave the laptop, so test is still measured once, locally (ADR 0005).

## 2. Kaggle account (once)

1. Sign up at kaggle.com.
2. Verify your phone number in your account settings. Kaggle unlocks the GPU and the notebook's internet access only after this. If the SMS code does not arrive, turn off any VPN and try again.

## 3. Upload the file as a private dataset

1. On Kaggle, go to **Datasets**, then **New Dataset**.
2. Drag in `hdfs_v1_sessions.parquet`.
3. Give it any title, for example `hdfs-v1-sessions`. Keep the visibility **Private**.
4. Create it.

## 4. Open the notebook on Kaggle

1. Go to **Code**, then **New Notebook**.
2. In the notebook's **File** menu, choose **Import Notebook**. Upload `ml/notebooks/kaggle_logbert.ipynb` from the repo, or paste the file's GitHub link.
3. In the right-hand panel:
   - **Add Input:** pick your dataset from step 3. The notebook finds the file in any dataset folder.
   - **Accelerator:** **GPU T4 x2**. The notebook uses one of the two GPUs.
   - **Internet:** **on**. pip needs it to install `logad`.

Menu names on Kaggle change now and then. If one is missing, look for the same words in the notebook's settings panel.

## 5. Run it

1. Optional: run the first cells interactively. The setup cell should print a GPU name, such as `Tesla T4`.
2. Click **Save Version**, choose **Save & Run All (Commit)**, and save.
3. Wait for the version to finish. No timing has been measured on Kaggle yet; expect tens of minutes rather than hours. Installing packages and scoring on the CPU take a large part of it.

The run stops with an error if anything is wrong. Common errors:

| Message                                 | Fix                                                                              |
| --------------------------------------- | -------------------------------------------------------------------------------- |
| `logad needs Python 3.12 or newer`      | Kaggle's image is too old: use Colab (below).                                    |
| pip cannot reach github.com             | Internet is off, or the phone is not verified yet (step 2).                      |
| `no hdfs_v1_sessions.parquet under ...` | The dataset is not attached: **Add Input** (step 4).                             |
| `No GPU: training will be slow`         | Accelerator is off: choose **GPU T4 x2** and run again.                          |
| `ParityError: ONNX output differs ...`  | The export disagrees with PyTorch. Download the output and share `metrics.json`. |

## 6. Download the result

1. Open the finished version. In its **Output** section, download `logbert_output.zip`.
2. Save it on drive D, in the repo's `ml/data/kaggle/` folder. That folder is ignored by git.

The zip holds:

- `metrics.json`: validation AP, the chosen g, timings, the GPU, and the parity check.
- `logbert.onnx`: the model for serving.
- `logbert.pt` and `logbert.json`: the PyTorch weights and settings.
- `scores_logbert.parquet`: the validation and test scores, without labels.
- `train_summary.json`.

Task 2.5 (`task ml:import-external`) reads the zip on the laptop. It joins the local labels, measures test once, and logs the result to MLflow.

## Colab instead (fallback)

1. Open colab.research.google.com, choose **File**, then **Upload notebook**, and pick `kaggle_logbert.ipynb`.
2. **Runtime**, then **Change runtime type**: **T4 GPU**.
3. Upload `hdfs_v1_sessions.parquet` with the file panel, into `/content`. A copy in the top folder of a mounted Google Drive also works.
4. **Runtime**, then **Run all**. Download `/content/logbert_output.zip` from the file panel.

Colab's free GPU time is not guaranteed and a session can end without warning. Kaggle is the main route.
