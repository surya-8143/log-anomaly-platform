# 90. Databases, Redpanda and MLflow on Kubernetes: one pod each, with a disk that stays

- **Status:** Accepted. Follows [ADR 0089](0089-the-platforms-charts.md). Changes its `cache` setting.
- **Date:** 2026-12-24

## Context

Until now the charts had only services that keep nothing: a new pod is as good as the old one. This one adds what they need to run: three Postgres databases, Redpanda, MLflow, and Toxiproxy, which stands between the shop and its database. All but Toxiproxy keep data, which must outlive their pods.

Usual ways to run these on Kubernetes are operators, such as CloudNativePG, and the makers' own Helm charts. Both bring copies on several machines, and there is one machine here.

Four things differ from Compose:

- **The programs are not ours.** Their images start as root, or name a user whose number Kubernetes cannot see. The namespaces only accept pods that are certainly not root.
- **Helm cannot read files outside a chart.** Redpanda's topics and Toxiproxy's proxy come from files that Compose mounts.
- **Nothing in Kubernetes says "start this after that".** Compose waits until a database is healthy.
- **An update replaces the pod.** Two Postgres processes on one disk would destroy the data.

## Decision

### The same shared chart, with a disk

A service with `volume` becomes a StatefulSet with one pod. Kubernetes never runs two of those at once, and gives a new pod the old one's disk. The disk stays when the release is removed: deleting it is a command of its own.

| Disk          | Size | Because                                     |
| ------------- | ---- | ------------------------------------------- |
| `platform-db` | 5 GB | 7 days of lines; 0.5 GB on the laptop today |
| `redpanda`    | 6 GB | the topics' own limits allow 4.6 GB in all  |
| `mlflow`      | 2 GB | 46 MB of models today                       |
| `mlflow-db`   | 1 GB | 70 MB today                                 |
| `orders-db`   | 1 GB | 76 MB today                                 |

Three settings of these pods are not obvious:

- **They have no liveness probe.** It would restart a database that is slow, which makes it slower. One that is not ready is only taken out of service, and one that crashed is restarted anyway.
- **`podManagementPolicy: Parallel`.** With one pod there is nothing to do in parallel. But without it, a broken update cannot be taken back (see below).
- **The disk is given to the pod's user once, not at every start.** That is quicker, and the usual way would open Postgres' files to its group.

### Postgres' disk is mounted exactly where its image has its volume

The image declares `/var/lib/postgresql/data` as a volume. If a chart mounts its disk one folder higher, the container puts an empty, temporary folder over it. Postgres then starts without an error, and **everything is gone with the next pod**. A test holds the path, and that the data is in a folder below it, as the image's own documentation advises.

### They run without root, as in Compose they need not

Each chart names the user by number: 70 for Postgres, 101 for Redpanda, 10001 for MLflow, 65534 (nobody) for Toxiproxy. Their file systems are read-only like those of our own images. Postgres and Redpanda each want one more folder to write to, which is in memory: `scratch`, which replaces `cache`.

Redpanda now talks to other nodes only on 127.0.0.1. There are none, and otherwise it guesses an address at each start. Compose has the same setting.

### The files are copied into the charts, and compared

`files` puts them into a ConfigMap, and a changed file starts a new pod. The tests fail if a copy differs from the original.

### Redpanda's topics are made by a Job

`setup` runs a command when the service answers. A Job cannot be changed once it is there, so its name ends with a hash of what it does: a changed topic list makes a new Job, and everything else leaves it alone. A Helm hook would run at every update, and Helm would wait for it.

### Nobody waits for anybody

Everything starts at once, and what finds its database missing stops and is started again. Kubernetes waits a little longer each time. The alternative is a container in each pod that waits, which is one more thing to keep right, and helps only at the first start.

### The databases name their callers

A new pod's own network rules start about a second late ([ADR 0089](0089-the-platforms-charts.md)); those of the pod it calls do not. So each chart here lists who may call it, and on which port: the shop's services reach Toxiproxy's proxy, and only the chaos controller the port that adds faults. MLflow has no address outside the cluster.

## What was checked

The two releases ran on k3d beside the running stack, whose live log lines were copied into the cluster's Redpanda. The cluster used 2.4 GB in all.

- **Everything starts from nothing.** All pods were ready after about 70 seconds, with empty disks and in no order. The detector then waited for a model, until those of the running stack were copied into MLflow.
- **The data stays.** Orders, log lines, anomalies, accounts, models, their files and the messages in Redpanda were counted before and after each of these. No number was lower:

  | What happened                              | All ready again after |
  | ------------------------------------------ | --------------------- |
  | All five pods with a disk deleted at once  | 16 s                  |
  | Their processes killed without warning     | 16 s                  |
  | Both releases removed, and installed again | 40 s                  |

- **A broken update can be taken back, but not with Kubernetes' default.** A database was updated to settings it cannot start with, then the release was rolled back. The broken pod stayed broken: Kubernetes waits until it is ready before it replaces it, which never happens. With `Parallel` the database was back within 7 seconds.
- **Updates touch only what changed.** One without a change replaced no pod. A changed topic list and Redpanda setting replaced Redpanda and made a new Job.
- **The network rules hold.** From inside each of the 14 pods, 19 addresses were tried: each reached what its chart names and nothing else. A pod in another namespace reached nothing.
- **A purchase goes through Toxiproxy.** With its proxy switched off, checkout answered 502; switched on, the next one was paid.
- **The same lines, the same verdict.** Both stacks stored the same lines, by their IDs: 5,642 that were copied afterwards, and 1,374 live ones. In the live minutes neither raised an alarm.

The first comparison looked bad: 885 false alarms about purchases. The lines of the last 20 minutes had been copied one partition after the other, so the payments' lines came 3 seconds after the rest, while the time in the lines had moved on by 20 minutes. The detector took the purchases for unfinished. A Collector sends lines as they are written, and with live lines there was no false alarm. But **whoever loads old lines into the platform must keep them in order of time.**

45 mistakes were planted in the charts, in Compose and in the copied files, one at a time. The first round of tests missed 4 of them: the kind of a pod with a disk, how the disk is shared, a port that a caller names and nobody opens, and a changed file that starts no new pod. Now all are caught.

## Consequences

- **An update of a database is a pause** of about 15 seconds for everything that uses it.
- **There is no backup** on the laptop; a server has one every night ([ADR 0102](0102-nightly-backups.md)). The disk is a folder on the one machine. On k3d it is inside the cluster: `k3d cluster delete` deletes it.
- **The sizes are not enforced on k3d.** Its storage is a plain folder. What keeps the disks small are the topics' limits and the 7 days that log lines are kept.
- **A password in the Secret cannot simply be changed.** Postgres reads it only when its disk is empty. That is the same in Compose.
- **A new major version of Postgres needs its data converted,** also as in Compose.
- **`rpk` in Redpanda's pod needs `-X brokers=127.0.0.1:19092`,** since a pod may not call its own Service.

## Alternatives considered

- **Operators** (CloudNativePG, Redpanda's own): copies, failover and backups. Each needs memory for itself, and usually rights in the whole cluster, for databases that run on one machine.
- **The makers' Helm charts:** hundreds of settings, of which these pods need about ten, and their own ideas about users and network rules.
- **A Deployment with a disk and `Recreate`:** also never two at once in an update. But when a machine stops answering, a Deployment starts another pod without knowing whether the first still writes. A StatefulSet waits.
- **Databases outside the cluster:** what a company would often do. There is no free one that fits, and phase 11 has one machine.
