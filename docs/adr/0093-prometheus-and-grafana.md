# 93. Prometheus and Grafana: who watches the platform

- **Status:** Accepted. Follows [ADR 0092](0092-the-chaos-controller-on-kubernetes.md). Uses the numbers of [ADR 0017](0017-traces-and-metrics.md) and [ADR 0059](0059-api-health-and-metrics.md).
- **Date:** 2026-12-25

## Context

The platform watches the shop. Nobody watched the platform. If the detector hangs, there are no incidents, and that looks exactly like a quiet day.

Every service has published its numbers since it was written: how many requests, how long they take, how many messages wait, how far it has come. Nothing read them.

## Decision

### Prometheus reads the numbers, Grafana draws them, both from files

Prometheus asks each of our eight services every 15 seconds, keeps the answers for two weeks (1 GB at most), and checks the alert rules. Grafana draws what Prometheus has.

What they do is in `observability/`: whom to ask, the rules, the data source and two dashboards. A dashboard cannot be changed in Grafana, only in its file. So a new cluster has everything from its first minute, and a change to an alert is reviewed like code.

Both run in Compose (profile `observability`) and in Kubernetes, with the same files.

### In Kubernetes they are a release of their own

`deploy/helm/observability` puts both into the namespace `observability`, from the library's template like every other service. If they were part of the platform, they would go away with it, or fail with the same broken update.

### One list of names, for Compose and for Kubernetes

Prometheus' file says `detector:8130`. In Kubernetes that name only means something inside the detector's own namespace. The library has a new setting, `namespaces: [shop, platform]`, which tells a pod where else to look for a name. The alternative was a second list with the long names, which could differ from the first unnoticed.

The names are written down and not discovered. Prometheus could ask Kubernetes which pods there are, but would need a login for that, and a service that is gone would be forgotten instead of being down.

The API is the exception, because it can have three copies. Its Service leads to one of them, another each time, and the numbers would jump between them. So the library now gives a service with `scale` a second name, `platform-api-copies`, which leads to every copy.

### The alerts are about the platform, not about the shop

There are 13. Five say that detection does not work or nobody hears of it, such as `NoLogLines`, `DetectionLate` and `DiscordRefuses`. The others say that something is wrong while it works.

None says anything about the shop. Finding out what is wrong there is what the platform is for, and rules written by somebody who knows the faults would be the answers to its exam. The second dashboard shows both next to each other: what happens in the shop, with the faults marked, and what the detector makes of it.

The rules compare with what was measured in normal operation, not with round numbers. The detector's lateness is taken at the moment when Prometheus asked. Compared with the time now, up to 15 seconds of Prometheus' own waiting were added.

### Grafana needs no account and calls nobody

Whoever reaches it may look and change nothing. There is no way to sign in, and no first administrator with the password `admin`. It is reachable from the machine itself only: on `127.0.0.1` in Compose, through `kubectl port-forward` in Kubernetes, where no other pod is let in.

Usage statistics, the search for updates, news and the installation of plugins are switched off. Its own alerting is, too: Prometheus checks the rules, and the first dashboard shows its answer. Its database holds nothing that is not in the files, so it is in memory.

The image is the full one. The smaller `-slim` has no way to read Prometheus: it would fetch that part from the internet at each start.
