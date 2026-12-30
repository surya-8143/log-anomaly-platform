# 107. Two jobs in the cluster retrain the models each week and decide about them each hour

- **Status:** Accepted. Runs what [ADR 0105](0105-retraining-and-its-gate.md) and [ADR 0106](0106-shadow-mode-and-promotion.md) decided, and changes what [ADR 0102](0102-nightly-backups.md) copies. [ADR 0108](0108-retraining-on-request.md) adds a third job, for a button in the dashboard, and the history of all runs.
- **Date:** 2026-12-30

## Context

`logad retrain` trains new models and gives them an exam. `logad promote` decides about them after a day of silent watching. So far a person has to type both commands, on a laptop that has the code, the Python packages and the way into the database.

A server has none of that, and nobody types there. The plan asks for a weekly CronJob: Kubernetes' way to start a program at certain times.

## Decision

**1. One new image, `retraining`,** with `logad` and only what the two commands need (`ml/Dockerfile`). PyTorch is not in it: these models are made with scikit-learn, and PyTorch is for the research on HDFS. The packages for figures and big files are left out too, and have their own extra now, `logad[benchmark]`.

**2. Two CronJobs,** in the chart `retraining` of `platform`:

| Job                  | When                                                                                 | What                                        |
| -------------------- | ------------------------------------------------------------------------------------ | ------------------------------------------- |
| `retraining-retrain` | Sundays at 3 o'clock in India. If the machine was off: when it is back, within 12 h. | Trains on the last four weeks. The exam.    |
| `retraining-promote` | Every hour                                                                           | Looks whether a trial is over, and decides. |

They have no password but that of platform-db, and may call platform-db and MLflow, and nobody else. Nobody can call them.

**3. Only one of them works at a time.** A retraining may replace the challenger that the other job is judging just then. So both take the same lock in platform-db, also when a person runs the command on a laptop. The second one waits up to 10 minutes and then gives up with a message. A dry run changes nothing and takes no lock.

**4. They are patient.** The network's rules let a new pod through some seconds after it starts, and each new try is a new pod: the backups failed because of this at first ([ADR 0102](0102-nightly-backups.md)). With `--wait 120` the command waits for MLflow and the database by itself. A person at the keyboard still hears at once that something is not running.

**5. A model says which code made it.** Its tag `git_commit` came from git, which the image does not have. The release writes the commit into the image.

**6. A trial is not in the nightly backup any more.** The backup has the minutes to train on, but not MLflow. After a loss MLflow would count versions from 1 again, and a new version 2 would get the 24 hours of the old version 2. For the same reason a refusal by the detector counts only for the same files, not for the same number.

## What was checked

**In a cluster on the laptop,** with the shop's own traffic and 28 recorded hours as the past:

- **The retraining** took 16 seconds and 311 MB. One new model passed the exam (2.4 false alarms an hour instead of 5.5), the other was turned down. The detector began the trial 7 seconds later.
- **The decision** was made by the same job with one number changed: 3 minutes of trial instead of 24 hours. Both models on trial then took over. The running detector switched 15 seconds later, without a restart, and found the next outage 27 seconds after it began.
- **By itself** the hourly job started at the planned minute and took 7 seconds.
- **Four weeks of minutes** (the recorded ones, copied) took 62 seconds and 788 MB. The limit is 1.5 GB.
- **Both jobs at once:** the second waited 51 seconds for the first. When a retraining's pod was killed, its lock was free 2 seconds later.
- **On a new server** the first retraining failed, four times: "the detector has kept no minutes". That is an answer, not a failure, and it ends well now.
- **The patience was not needed** in the one try without it, as the program takes some seconds to load. It stays, because MLflow or the database may also be starting just then.

**Without the packages that the image lacks:** a test runs both commands in a Python that cannot import them. Much is imported only when it is used, so a missing package would otherwise show on the first Sunday. The test found one while it was written: the MLflow helper loaded the figures.

**Planted mistakes:** 65, one at a time, in the lock, the waiting, the image and the charts. One was missed at first: a job whose pod starts again in place, so that what the failed try said is lost. It has a check now, and all 65 are noticed.

**A gap found by writing down the consequences:** point 6. A restored server would have given a new model the trial of an old one with the same number.

## Consequences

- **The loop is closed.** Traffic becomes training data, a new model has to win an exam and stand a day beside the old one, and then the detector runs it. Nobody has to do anything.
- **It needs faults to learn from.** A retraining asks for 6 whole chaos faults in the last four weeks. On a server they come from visitors who press the button. Without them the job ends with "not trained: …". The dashboard shows that too since [ADR 0108](0108-retraining-on-request.md).
- **Nobody is told when a job fails.** Argo CD shows it as "Degraded", and the dashboard why a retraining failed ([ADR 0108](0108-retraining-on-request.md)).
- **The trained models are only in the server's MLflow, without a copy.** After a loss `task server:models` brings the shipped ones, and the next retraining makes new ones from the minutes in the backup.
- **An eleventh image** is published, scanned and signed with the others. It is public from the first time on.
- **Up to 0.8 GB of memory** for about a minute each week. The server has 12 GB.
- **An image of 1.2 GB,** most of it the numeric packages. It is the largest of ours after MLflow's.
- **A chart can have timed jobs now** with one line, `library.timetable`. The backup uses the same frame.
- **`task k8s:up` does not wait for such jobs.** One that failed last night would otherwise stop the start.

## Alternatives considered

- **The API starts the jobs,** since an admin's button comes next anyway. It would need the right to start programs in the cluster, and it is the part that faces the internet.
- **One job that does both.** They have different times: a week, and "a day after the retraining, whenever that was".
- **The detector retrains itself.** It would need the training packages and five times its memory, and a mistake in the training could stop the detection.
- **Copying MLflow every night too.** Its database and its files would have to fit together, and a week's model can be made again in a minute.
- **A program for workflows** such as Airflow or Argo Workflows. That is a server more to look after, for two commands.
