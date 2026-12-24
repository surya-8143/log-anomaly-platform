# 89. The platform's charts: only the API is scaled, and three services never overlap

- **Status:** Accepted. Follows [ADR 0088](0088-helm-charts.md).
- **Date:** 2026-12-24

## Context

[ADR 0088](0088-helm-charts.md) made one shared chart for every service, and used it for the shop. This one adds the platform's own five: log-ingestor, detector, correlator, platform-api and the dashboard. The chaos controller follows with its rights in task 10.4, the databases, Redpanda and MLflow in 10.3.

The plan asks for automatic scaling of the API and the ingestor, and for PodDisruptionBudgets.

Three things do not carry over from the shop:

- **The ingestor, the detector and the correlator must each run alone** (ADR [0026](0026-log-ingestor.md), [0041](0041-incident-correlator.md)). Each keeps what it learned in its own memory. Two ingestors would give one message two IDs; two correlators would tell Discord everything twice.
- **Several copies of the API can start at the same moment,** and each runs the migrations first.
- **The dashboard's nginx had Docker's DNS server and the API's short name in its settings.** Kubernetes has another DNS server, and nginx does not complete short names.

## Decision

### Only the API is scaled

A second ingestor would have nothing to do, so scaling it would cost memory and bring nothing. One was enough for 2,000 lines a second ([ADR 0074](0074-load-tests.md)); the shop writes less than one.

The API is one process and can use one core. At 100 requests a second that was not enough ([ADR 0077](0077-line-counts-per-minute.md)). So there is another copy as soon as they use half a core each on average, up to three. On the laptop it starts with one, on a server (`values-prod.yaml`) there are always two.

A PodDisruptionBudget lets Kubernetes take away only one copy at a time on purpose, such as when a machine is emptied for an update. The other services have none: with one copy it would only block that work.

Each copy counts its own rate limits ([ADR 0058](0058-rate-limits-and-cors.md)), so with three copies a client may get up to three times as many requests through. That is still a limit, and one shared by all copies would need another database.

### Three services stop before the next one starts

Kubernetes usually starts the new pod first. With `single: true` in a chart, the old pod is gone before the new one starts.

It looked unnecessary. Each of the three holds a lock in the database, so a new one would wait for the old one, and take over at once. That was tried first, and measured:

| Update             | The service stands still | After the database has restarted     |
| ------------------ | ------------------------ | ------------------------------------ |
| New pod first      | 0.1 to 0.4 s             | **two detectors at once, for 6.4 s** |
| Old pod gone first | 7 to 11 s                | still only one                       |

The lock belongs to a connection, and the database forgets it when it restarts. The detector and the correlator do not notice, and work on without it. The ingestor writes all the time, so it fails, is restarted and takes the lock again.

Nothing is lost while a service stands still: the lines wait in Redpanda. So the slower way is the better one.

### One migration at a time

`platform-api migrate` now holds a lock of its own until the tables and the admin account are there. Here a lock is enough: it is needed for seconds, and a database that restarts ends the migration too.

### The dashboard asks its container for the DNS server

`dashboard/api.conf.template` holds the two lines that differ between Compose and Kubernetes. When the container starts, a script that nginx's image already has fills in `API_URL` and the DNS server from `/etc/resolv.conf`. Without `API_URL` nginx does not start.

### Two more settings in the shared chart

- **`cache`:** a folder that is gone with the pod. The detector keeps its models there, 76 KB. A container that is restarted finds them again without MLflow. A new pod needs MLflow, which a volume that outlives the pod would avoid; that is not worth a volume.
- **`network.internet`:** HTTPS to addresses outside. Only the correlator has it, for Discord. Private addresses are left out, and the cluster's own are among those.

## What was checked

The charts ran on k3d beside the running stack, whose live log lines were copied into the trial's Redpanda. Stand-ins took the place of the database, Redpanda and MLflow.

- **They start.** With an empty database, everything was ready after 15 seconds, and no container had to be restarted.
- **No line is lost or stored twice.** In 28 minutes, with the three services replaced seven times and the database restarted twice, the trial stored exactly the 6,650 lines of the running stack, by their IDs.
- **The API can be replaced under load.** It was replaced twice while three readers asked through the dashboard: 5,248 requests, none failed.
- **It scales.** Under 24 readers one copy used 1.26 cores, and 42 seconds after they began there were three. One copy answered about 85 requests a second, three about 183, and the slowest 5 % took at least 270 instead of 370 ms. About five minutes after the load there was one copy again.
- **Three copies can start at once.** The first try found a mistake: the lock did not cover the admin account, two copies both created it, and one failed in each of four rounds. With the lock around both, none failed in three.
- **The budget holds.** Of two copies evicted one after the other, the second was refused until the first was replaced.
- **A database that is down takes no pod away.** The API's pods stayed in service and answered with their own error.
- **The network rules hold.** Every service reached what its chart names and nothing else, among 13 addresses with Kubernetes itself and the internet.

One thing about the network rules was new: **a pod's own rules start about a second after the pod.** Until then it may call anybody who does not refuse. The rules of the pod it calls hold from the first moment. So the charts name every call on both sides, and the databases' charts (10.3) must name their callers.

42 mistakes were planted in the charts and in Compose, one at a time. The tests caught all of them.

## Consequences

- **An update of the pipeline is a pause of about 10 seconds,** which shows on the dashboard as lines that come late.
- **The lock does not protect against everything.** After a restart of the database, a detector or correlator that is started by hand would run beside the one in the cluster. Checking the lock while working would close that.
- **Going back to an older version stops at its migrations,** if the newer one had added some: the older image does not know them. That is the same in Compose.

## Alternatives considered

- **Several ingestors, each with its own partitions:** the way to more than 2,000 lines a second. It needs one place that gives out template IDs, for a load that nobody has.
- **Scaling by the number of waiting messages** (KEDA): right for a service that reads from Kafka, but none of ours can use a second copy.
- **A StatefulSet for the three:** it also never runs two at once, and brings names and volumes that nobody needs.
