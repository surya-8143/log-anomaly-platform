# 91. The Collector on Kubernetes: one pod per machine, one configuration for both

- **Status:** Accepted. Follows [ADR 0090](0090-stateful-services-on-kubernetes.md). Extends [ADR 0024](0024-otel-collector-docker-logs.md).
- **Date:** 2026-12-24

## Context

With the databases and Redpanda in the cluster, two parts of the pipeline were missing: the OpenTelemetry Collector, which picks up the shop's log lines, and the simulated shoppers, without whom there are none.

Kubernetes keeps what a program writes on the machine it runs on, in `/var/log/pods/<namespace>_<pod>_<id>/<container>/<restarts>.log`. Three things about that differ from Docker:

- **The format.** Docker writes JSON, with the labels of the container. Kubernetes writes a text line, in pieces if it is long, and who wrote it is in the path.
- **Only root may read the files,** and a pod only sees them if it may mount folders of the machine. The namespaces `shop` and `platform` refuse both ([ADR 0088](0088-helm-charts.md)).
- **When a pod is deleted, its files are too.** Docker keeps them until the container is removed.

## Decision

### One Collector on each machine, in a namespace of its own

The chart `deploy/helm/collector` makes a DaemonSet: Kubernetes runs one of its pods on every machine, also on those that join later. It is a release of its own in the namespace `collector`, the only one that allows folders of the machine. So the looser rules hold for this one pod and for nothing else.

The pod does not come from the library's service template, whose pods never see the machine and are never root. It uses the template's other parts. It is root, but without any of root's special rights:

| It may                                    | It may not                                                |
| ----------------------------------------- | --------------------------------------------------------- |
| read `/var/log/pods`                      | change anything there                                     |
| write to `/var/lib/log-anomaly-collector` | write anywhere else but in `/tmp`, which is in memory     |
| call Redpanda, and DNS                    | call anybody else, or be called                           |
| open files that belong to root            | use the machine's network, see its processes, gain rights |

### The same configuration as in Compose

`deploy/otel-collector/config.yaml` now reads both. The Collector recognises the format of each line by itself. Four settings, whose defaults are those for Docker, say the rest: which files, that the path names the service, where to begin, and Redpanda's address. After the first few steps a line looks the same wherever it came from.

Two files would have been simpler to read, but every rule after those steps would be there twice, and the detector's models depend on them.

The path also gives the pod's name and ID. They are dropped: the message key is made from everything that describes the sender, and a new pod would change it.

### On a new machine it reads files from their beginning

Compose starts at the end of the files that are there at the very first start, since Docker keeps those of many days. On a machine that has just joined, the shop's pods may write before the Collector's image is there. In the first trial it missed four lines that way.

### It never gives up on Redpanda

This was a mistake in Compose too, since [ADR 0024](0024-otel-collector-docker-logs.md): that one says the reader waits when the Collector cannot take more lines. It did not. By default the Collector gives up on a batch after 5 minutes, and drops new lines when its queue of 1,000 places is full, which on the laptop took 6 minutes.

Now both the sender and the reader try again for as long as it takes. When the queue is full, nothing more is read, and the lines wait in their files. The limit is now the size at which Kubernetes and Docker begin a new file, 10 MB for each container.

### The shop is asked for its health as often as in Compose

Compose asks each service every 10 seconds whether it works. Kubernetes asks two questions, whether a pod may get requests and whether it is alive, and the charts had it ask 18 times a minute instead of 6. In the shop each answer is a line in the log, and **how many of those lines come in a minute is one of the numbers that the detector's models learned.** A healthy shop would have looked wrong for ever.

Now `/healthz` is asked every 10 seconds, and the second question goes to `/metrics`, which is not logged. A test compares the interval with Compose.

### Redpanda tells its whole name

A Kafka client asks the first address where the data is, and then calls the address in the answer. `redpanda` means nothing in another namespace, so Redpanda now answers `redpanda.platform.svc.cluster.local`.

### The shoppers are a service without a port

`port` is optional in the library now. Without one, a service has no address and no probes. The shoppers' five scripts are copied into the chart and compared, like the other files ([ADR 0090](0090-stateful-services-on-kubernetes.md)).

## What was checked

On k3d, with the cluster's own shoppers. A second link to each log file kept the files of deleted pods, so that every line written could be compared with the database.

| What was done                                             | Lines lost | Extra trace alarms |
| --------------------------------------------------------- | ---------: | -----------------: |
| All of the shop's pods replaced                           |          0 |                    |
| The Collector killed                                      |          0 |                    |
| Redpanda away for 6.5 minutes, before the correction      |        254 |                    |
| The same after it                                         |          0 |          at most 7 |
| The Collector's release removed for 40 s, installed again |          0 |                  3 |
| The same, with its note of how far it had read deleted    |          0 |                613 |
| A pod of the shop deleted while the Collector was away    |         13 |                    |

Where the last column is empty, it was not looked at. After the outage it also holds the minutes in which the shop and the platform were upgraded.

In seven quiet minutes each service was asked for its health as often as in Compose, about 5.5 times a minute, and the detector raised no alarm in the cluster. The Collector's pod reached Redpanda and none of the other 15 addresses, the shoppers only the storefront, and three pods that tried to call the Collector were refused.

41 mistakes were planted, one at a time, in the charts, the copies and Compose. The tests caught 40. Nothing noticed when the Collector began at the end of the files, so a test was added. The Collector's own test now runs twice, with files as Docker and as Kubernetes write them, and expects the same records.

## Consequences

- **A pod that is deleted while the Collector is away takes its last lines with it.** In the trial those were 13. So the Collector and the shop should not be updated at the same moment. A crash is harmless: the file stays.
- **Whoever can change the `collector` namespace can read every pod's log files.** That is why nothing else is in it.
- **After a pause the detector raises a few false alarms about single requests.** The Collector reads the services' files side by side, not in the order of time, so a request's lines from one service can come long after those from another. If the note of how far it has read is lost while the files are still there, it reads them all again: each line is stored once, but the detector judges the old requests anew. Compose has the same Collector, so it should be the same there, but that was not tried.
- **After a long outage of Redpanda the detector may start up to 5 minutes late.** It ends itself when it cannot reach Redpanda, and Kubernetes waits longer before each new start. It then goes on where it stopped.
- **Two stacks on one laptop make the everyday detector raise false alarms at night.** The median answer then takes 0.5 ms instead of 0.2 ms, and with 20 lines a minute nothing hides that. The models learned from a machine with nothing else to do. The charts are not the cause, but they are a reason to stop Compose first.
- **How far the files were read stays on the machine** when the release is removed, like the databases' disks.

## Alternatives considered

- **A user without root's number, in root's group:** the files can be read by that group. But the folder for how far it has read is made for root alone, so a second container, as root and with the right to change owners, would have to prepare it at each start.
- **A sidecar in every pod of the shop:** no root and no folder of the machine, but three Collectors instead of one, and the shop would have to write its lines into files.
- **The shop's services sending their lines themselves:** decided against in ADR 0024. The platform reads what any program writes.
- **The OpenTelemetry Operator, or its Helm chart:** for many Collectors of several kinds. Here there is one.
