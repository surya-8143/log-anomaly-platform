# hdfs_tiny

A 229-line slice of the real Loghub HDFS_v1 dataset for tests and CI: every line of 10 blocks (7 normal, 3 anomalous), with their labels.

- **Source:** Loghub HDFS_v1, Zenodo record [10.5281/zenodo.8196385](https://doi.org/10.5281/zenodo.8196385), by Jieming Zhu, Shilin He, Pinjia He, Jinyang Liu and Michael R. Lyu.
- **License:** [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The lines are unchanged; only a subset was selected.
- **Regenerate** (from `ml/`, after `task ml:download`): `uv run python scripts/make_hdfs_fixture.py`
