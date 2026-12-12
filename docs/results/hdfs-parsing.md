# HDFS_v1: parsing and sessionizing check

How well `logad` turns the 11.2 million raw HDFS_v1 lines into templates and block sessions, measured line by line against Loghub's reference.

Reproduce (from the repo root, after `task ml:download`): `task ml:parse`, `task ml:sessionize`, `task ml:check-parse`.

## Data

- **Dataset:** Loghub HDFS_v1, [Zenodo 10.5281/zenodo.8196385](https://doi.org/10.5281/zenodo.8196385) (CC BY 4.0), `HDFS_v1.zip` pinned by MD5 `76a24b4d9a6164d543fb275f89773260`.
- **Lines:** 11,175,629, all of them in the expected HDFS format (0 malformed).
- **Sessions:** 575,061 blocks, 16,838 of them anomalous (2.93 %).

## Sessions match the reference exactly

Every one of the 575,061 blocks has the same number of lines, in the same order, as Loghub's `Event_traces.csv`. There were 0 length mismatches, which also gives a position-by-position pairing of our templates with the reference events.

### Chronological split (60 / 20 / 20 by block start time)

| Split | Sessions | Anomalies | Anomaly ratio | Mean length | Block start times                         |
| ----- | -------: | --------: | ------------: | ----------: | ----------------------------------------- |
| train |  345,037 |    11,158 |        3.23 % |       21.12 | 2008-11-09 20:35:18 → 2008-11-11 04:17:26 |
| val   |  115,012 |     4,000 |        3.48 % |       18.46 | 2008-11-11 04:17:27 → 2008-11-11 07:42:33 |
| test  |  115,012 |     1,680 |        1.46 % |       15.36 | 2008-11-11 07:42:33 → 2008-11-11 11:04:13 |

The test split has less than half the anomaly ratio of train and validation, and shorter sessions: the last hours of the trace behave differently. A threshold tuned on validation may therefore not transfer perfectly to test. That is the honest cost of a chronological split, and why the benchmark reports precision and recall, not just accuracy.

## Parsing accuracy

**Metric:** grouping accuracy (GA), from Zhu et al., [_Tools and Benchmarks for Automated Log Parsing_](https://arxiv.org/abs/1811.03509), ICSE-SEIP 2019. A line counts as correct only if its template contains exactly the same lines as one reference event. The paper reports **GA 0.998** for Drain on a 2,000-line HDFS sample.

| Drain settings                        | Path mask | Templates                            | GA         | Merges | Notes                                                              |
| ------------------------------------- | :-------: | ------------------------------------ | ---------- | -----: | ------------------------------------------------------------------ |
| similarity 0.5, depth 4 (common)      |    no     | 46                                   | 0.8457     |      1 | E11 + E8 merged (below)                                            |
| similarity 0.5, depth 8               |    no     | 46                                   | 0.8457     |      1 | depth cannot help: Drain3 never routes on the last token           |
| similarity 0.4, depth 8 (Drain3 dflt) |    no     | 46                                   | 0.8457     |      1 | same merge                                                         |
| similarity 0.9, depth 4               |    no     | 2,482 in the first 500 k lines alone | not run    |      – | one template per file path, 15× slower; stopped                    |
| **similarity 0.9, depth 4 (chosen)**  |  **yes**  | **53**                               | **0.9984** |  **0** | only harmless splits remain; the path regex costs about 15 % speed |

GA is measured on all 11,175,629 lines, against the paper's 2,000-line sample.

## Finding: a failure event hidden in a normal template

With the common settings (depth 4, similarity 0.5, no path mask), Drain merged two different reference events into template 3, `PacketResponder <NUM> for block <BLK> <*>`:

| Reference event | Meaning                                                  | Lines     |
| --------------- | -------------------------------------------------------- | --------- |
| E11             | `PacketResponder … for block … terminating` (normal)     | 1,706,679 |
| E8              | `PacketResponder … for block … Interrupted.` (a failure) | 49        |

**Why:** the messages differ only in their 6th and last token, so their similarity is 5/6 ≈ 0.83, well above the 0.5 threshold. Drain routes messages through its tree by their first _depth − 2_ tokens, so with depth 4 it never looks at token 6 before comparing.

**Why it matters:** this is the dangerous kind of parsing error. **All 46 blocks that contain E8 are labelled anomalous (100 %, against a 2.9 % base rate)**, so E8 is a perfect anomaly signal. The merge hides it inside the most common normal event, where no model downstream can see it. Because GA scores a merged template as wrong in full, this one merge also costs 15 % of all lines.

**Why depth does not fix it:** Drain3's `tree_search` stops routing before a message's last token, at any depth (confirmed in the source and by the depth-8 runs above). Only the similarity threshold can separate the two messages, and it would need to be above 0.83.

**Why a higher threshold alone fails:** at 0.9, every `allocateBlock` line with a different file path became its own template. The loose 0.5 threshold had been quietly absorbing the unmasked paths, and the same looseness swallowed E8.

**Fix:** mask file paths (`<PATH>`) like block IDs and IPs, then use similarity 0.9. With every variable part masked, Drain only merges near-identical messages. A regression test (`test_tuned_settings_keep_a_failure_word_apart`) keeps the two events apart.

## Templates never seen in training

The feature vocabulary (task 1.4) is fitted on the train split only, as in production. 50 of the 53 templates appear in training. The other 3 first appear in the validation period and are counted in the `OOV` feature:

| Template                                                                          | Lines |
| --------------------------------------------------------------------------------- | ----: |
| `Adding an already existing block <BLK>` (Loghub E1)                              |    10 |
| `Exception in receiveBlock for block <BLK> java.io.IOException: Broken pipe`      |     3 |
| `PacketResponder <BLK> <NUM> Exception java.io.IOException: The stream is closed` |     2 |

**10 validation sessions contain an unseen template, and all 10 are anomalous.** No test session does. "Never seen before" is a perfect but rare signal here; the live detector uses the same idea as its new-template rate.

## Splits (harmless)

Some reference events map to several of our templates. These do not hide anything; they only add features:

- **E25, E18** (`ask … to replicate …`, `Starting thread to transfer …`) split by how many datanodes the line lists. Drain never merges messages with different token counts.
- **E7, E14, E10** (`writeBlock … received exception`, `Exception in receiveBlock`, `PacketResponder … Exception`) split by Java exception type (`IOException`, `EOFException`, `SocketTimeoutException`, …). This is arguably more useful for anomaly detection than one generic "exception" event.
