# 104. The detector keeps every minute, counted, for the models that come after

- **Status:** Accepted. Adds two tables to [ADR 0036](0036-anomalies-and-detector-tables.md), and a second source of training data beside the export of [ADR 0032](0032-shop-dataset-export.md).
- **Date:** 2026-12-30

## Context

The models are to be trained again every week (12.3), on what the shop does now. But the log lines are deleted after a week ([ADR 0028](0028-log-retention.md)), as a day of them takes 250 MB. A week is too short, and the last campaign of faults, which a new model has to pass, may be older than that.

The training must also know which data is normal. If a model learns from an outage, it takes the next one for normal.

## Decision

**The detector keeps what training needs of every minute it judged,** in two new tables:

| Table                       | One row for             | With                                                                               |
| --------------------------- | ----------------------- | ---------------------------------------------------------------------------------- |
| `detector.training_windows` | each service and minute | how many lines of each kind it wrote; its errors, warnings, requests, answer times |
| `detector.training_traces`  | each pattern and minute | how many requests had that pattern (which lines a request wrote)                   |

The detector already has both when it judges a minute. They hold only counts and kinds of lines, no message, order or customer.

**Everything is counted, nothing is sampled.** The plan said samples. But the shop has about 20 patterns, however many requests come: 253,000 requests made 18,600 rows. A sample would take more room, and could miss the rare patterns. Those are the ones that matter, because the trace model alerts on every pattern it did not learn.

**A minute is stored whole, once everything in it is judged,** 20 seconds after its end. A restart loses the minute that is open. The training leaves out the minutes beside such a gap anyway.

**Four weeks are kept** (`TRAINING_DAYS`); what is older is deleted every hour. They take 200 MB, and are in the nightly backup ([ADR 0102](0102-nightly-backups.md)).

> **Changed by [ADR 0105](0105-retraining-and-its-gate.md):** the minutes of a _minor_ incident, without errors or a silent service, now count as normal. Left out are those of the others.

**What is normal is decided when the data is read** (`logad training-data`), because a fault or an incident is often known only later. A minute is normal unless it overlaps

- **a fault that chaos made,** from the request until 2 minutes after its end, as in every other place; or
- **an incident,** from its first anomaly to the end of its last one. While an incident is open, all minutes since its start count.

Every minute is written to the file with the fault and the incident it overlaps, and the training skips those that are not normal.

**If the shop was changed on purpose, incidents may count as normal.** The old model takes the new behaviour for an incident that does not end. By the rule above, no model could ever learn it. `--incidents-are-normal --since <time of the change>` says that these incidents are the change. Faults are never normal.

**After a restart the detector reads the last hour's lines back** from the new table. So the drift of the lines ([ADR 0103](0103-drift.md)) is known at once, and not only an hour later.

## What was checked

**The same models.** From made-up traffic with faults, the window models trained on what the detector kept are the ones trained on the log lines, to the last digit: the same kinds of lines, thresholds and scores. The trace model has the same patterns with the same counts. On the recorded chaos checks of 16 December, with real faults, every kept minute is the one that `logad export` makes from the lines.

**The size,** with 28 recorded hours (400,000 lines) repeated to four weeks:

|                                      |                                                |
| ------------------------------------ | ---------------------------------------------- |
| On disk                              | 200 MB; the lines would take 7 GB              |
| Reading it all                       | 13 seconds, 580 MB of memory at most           |
| The same with every line written out | 1.4 to 2 GB of memory, so each kind is counted |
| Reading an hour back at the start    | 76 ms                                          |

**What leaving out the incidents costs.** On the laptop, 13 % of the minutes are in an incident although chaos did nothing: false alarms, most of them because the laptop was busy. Those are normal minutes with high scores. If no model ever sees them, the next one could be stricter, and so on. So a model was trained on 17 recorded hours, and its false alarms were counted in the 11 hours after:

| Alarms an hour                                  | orders | payments | storefront | all |
| ----------------------------------------------- | ------ | -------- | ---------- | --- |
| Every minute counts as normal                   | 3.1    | 0.5      | 2.6        | 6.2 |
| Incidents left out until their last anomaly     | 5.0    | 0.5      | 0.9        | 6.4 |
| Incidents left out until they are marked closed | 5.0    | 0.5      | 0.9        | 6.4 |

In total it makes hardly a difference, but orders did get stricter. The check before a new model is used (12.3) has to notice that. The third row leaves out 29 % of the minutes instead of 13 %, and is no better.

**A flaw that the tests found:** a request whose lines come very late is judged by its first line alone. Half a request would have been learned as a whole one. Such requests are now left out. In normal operation there are none.

**Planted mistakes:** 69, one at a time. Four were missed at first, and the tests now find them: warnings counted as errors, a service that is gone breaking the restart, only the first 10,000 rows read, and a minute in both a fault and an incident counted twice. One more changed nothing, as the line it removed did nothing; that line is gone.

## Consequences

- **A new model can learn from four weeks,** and be tried on every campaign in them.
- **Whoever has the stack running** gets the tables at the next `task up`. The first useful training is about a day of traffic later.
- **A service the model does not know is kept too,** or no model could learn it. It counts as silent only from its first minute on.
- **A fault that nobody noticed counts as normal.** So does a slow start before the first alarm.
- **The data depends on the rules for kinds of lines.** If those change, the old minutes no longer fit, and the training must start from the change (`--since`).

## Alternatives considered

- **Keeping the log lines longer:** 7 GB for four weeks, with messages that nobody needs for this.
- **Files (Parquet) in the bucket or on a disk:** smaller, but a second place to look after, to clean and to back up. The minutes also belong with the scores, which are stored in the same step.
- **More columns in `detector.window_scores`:** a score is one model's opinion, and a new model on trial (12.3) has its own about the same minute. The scores are also kept for good.
- **Marking a minute as normal when it is stored:** wrong as soon as an incident is opened a minute later.
- **Letting a person say "false alarm" in the dashboard:** the best answer to the question of the incidents, but much more work. The check in 12.3 has to be good enough without it.
