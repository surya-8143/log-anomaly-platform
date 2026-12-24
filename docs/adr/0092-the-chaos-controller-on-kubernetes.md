# 92. The chaos controller on Kubernetes: a crash is a deleted pod

- **Status:** Accepted. Follows [ADR 0091](0091-the-collector-on-kubernetes.md). Extends [ADR 0030](0030-chaos-controller.md).
- **Date:** 2026-12-25

## Context

The chaos controller breaks the shop on purpose. Five of its six faults go through Toxiproxy or the shop's own fault hooks, and work anywhere. The sixth, `payments_crash`, needs whoever runs the containers. In Compose that is Docker, through a socket that can do anything to every container on the machine. The controller limits itself to the shop's services, but nothing holds it to that.

Kubernetes has no such socket. It has an API, and says for each account what it may do there.

## Decision

### A crash deletes the service's pods, at once

`KubernetesBackend` lists the pods with the service's name and deletes each with a grace period of 0. Its Deployment makes a new one. Healing is nothing to do, since Kubernetes starts by itself what stopped.

It talks to the API with `httpx`, which the service already has. That is two kinds of request. The official client for Python would be a large package for them.

`KUBERNETES_URL` says which backend it is. Without it, everything is as before.

### The shop says who may do that

The permission is in the shop's chart, not in the controller's: a Role in the namespace `shop` with **list and delete, for pods**, and nothing else. It is given to one account, `chaos-controller` in `platform`. So who reads the shop's chart sees who may harm it, as with the network rules ([ADR 0088](0088-helm-charts.md)).

What Kubernetes cannot say is "these three services, but not their database", whose pod is in the same namespace. The list of services in the code still does that, as in Compose. Nothing would be lost if it failed: the database's disk stays when its pod goes ([ADR 0090](0090-stateful-services-on-kubernetes.md)).

### Only this service has a login

The library has a new setting, `kubernetes: true`. It makes an account, and gives the service's container that account's token as a file, which Kubernetes replaces about once an hour. The container that prepares the database before it does not get the token, and no other service has an account of its own.

The setting also opens the network to Kubernetes' API. That is not a pod, so a network rule cannot name it. The rule allows any address, but only on port 6443, where nothing else in the cluster answers.

### The rights are tested with a real Kubernetes

A made-up API would accept whatever the test's author believes. k3s can run without the part that starts containers: then it is only the API, is ready in 10 seconds and needs no special rights. The test applies the shop's own file with the permission, signs in as the controller, and looks at what Kubernetes allows and what it refuses.

### The cluster has no swap

`memory_leak` fills the storefront's memory until its limit kills it. On k3d it was not killed. It hung for a minute, did not answer the request that switches the fault off, and the campaign ended as failed.

Kubernetes allows the container no swap, but says nothing of the pod around it, which has the same limit and reaches it first. As long as the machine has swap, the kernel does not give up on the pod. It throws the program's own code out of memory and reads it again, about 100,000 pages a second, and nothing else gets done. The liveness probe ended that after a minute.

With swap switched off for the whole cluster, the storefront is killed at its limit, as in Compose, which allows no swap either ([ADR 0020](0020-shop-in-compose.md)). Kubernetes usually refuses to start on a machine with swap; k3s does not. So the command that makes the cluster has to see to it (task 10.5).

## What was checked

On k3d, with the whole platform and the shop in the cluster and its own shoppers:

- **A campaign of all six faults** ended without an error, after swap was switched off. The detector found all six, in 37 s at the median (`logad chaos-eval`). One campaign is enough to say that it works, not how well: the quiet gaps were only 60 to 80 s, so one incident lasted through all of it and false alarms could not be counted.
- **A crash** left no pod for about a second, and a new one was ready 4 to 5 s after the old one was gone. No line of the shop's three services was lost, those of the deleted pods included.
- **From inside its pod** the controller could list the shop's pods. Kubernetes refused the other eight things that were tried: the platform's pods, both Secrets, the machines, deleting a Deployment, deleting a pod of the platform, reading a pod's log and running a command in one. The network refused the shop's database.

36 mistakes were planted, one at a time, in the charts and the service. The tests caught all of them; two only with the real API.

## Consequences

- **The platform's Secret needs `fault-token`, the same as the shop's.** Without it the controller's pod does not start, and says why.
- **`shop` can be installed before `platform`.** Kubernetes accepts a permission for an account that does not exist yet.
- **A crash on Kubernetes is a little politer than in Compose.** Docker kills the process. Kubernetes ends a deleted pod's process after about a second, and asks it to stop first, so the log has the line "payments stopping". Nobody reaches the pod in that second. The detector does not depend on that line: "payments starting" and "payments started", which every crash leaves, are as new to its model.

## Alternatives considered

- **Killing the process inside the container** (`kubectl exec`): closer to a real crash, but the right to run a command in a pod is the right to do anything in it, such as reading its secrets.
- **An admission policy that names the three services:** Kubernetes itself would then protect the shop's database from the controller. It would be a rule for the whole cluster, to guard against a mistake in one list in our own code, whose worst result is a pod that starts again.
- **Deleting the pod when a fault cannot be switched off:** the campaign would have gone on in spite of the hanging storefront. But when the controller starts, it switches off every fault, and it would then delete pods that are only slow to start.
- **Chaos Mesh, or LitmusChaos:** they can do much more, and need much more: programs with root's rights on each machine. The faults, their records and the dashboard's page for them would have to be built around it again.
