# 88. One shared chart for every service, and two releases: the shop and the platform

- **Status:** Accepted. Follows [ADR 0087](0087-containers-that-change-nothing.md).
- **Date:** 2026-12-24

## Context

Task 10.2 asks for a Helm chart per service and an umbrella chart that installs them together. Each needs probes, resources and network rules, some also automatic scaling.

The platform has nine services of its own that are alike in most of this: one container, one port, the same security settings. Written out, that is over 150 lines of YAML for each, and a rule that is changed has to be changed nine times.

Compose already describes the same services, and stays the way to run them on a laptop. So there are now two descriptions that must agree.

## Decision

### A library chart holds the rules

`deploy/helm/library` has one template for a whole service. A service's chart is its `values.yaml` (port, settings, secrets, probes, memory, who it talks to) and one line that calls the template. A setting that the template does not know stops Helm, because Helm itself ignores a misspelled one.

### Two umbrella charts, each with its own namespace

`deploy/helm/shop` is the demo shop, `deploy/helm/platform` will be what watches it. The plan had one umbrella. Two fit better:

- The chaos controller may delete pods in the namespace `shop` and nowhere else (task 10.4). Kubernetes grants such a right per namespace.
- The shop stands for somebody else's system. It can be installed, updated and removed without the platform.

The services' charts are plain folders in the umbrella's `charts/`. Only the library has to be packed (`helm dependency build`).

### What each pod gets

- **The strictest of Kubernetes' security standards** (`restricted`), and the read-only file system of ADR 0087. No pod gets a token for Kubernetes.
- **No calls that are not listed.** A namespace starts with "nobody may call anybody". Each chart then names who may call its service and whom it may call.
- **Three probes.** A service has two minutes to start. After that it is restarted if it does not answer at all.
- **A database that is down does not take a service away.** The usual advice is to stop sending requests to a pod whose database is unreachable. Here that would hide the fault: the orders service could no longer answer with an error or log it, and those lines are what the detector reads. So the database is checked only at the start.
- **One copy of each shop service,** without a PodDisruptionBudget. A fault is switched on inside one process, and the carts are in another's memory. With one copy, a budget would only block maintenance.
- **Five seconds to say goodbye.** A pod that is replaced goes on answering while the others learn that it is going. Otherwise every update would show up as failed requests, which the detector would report.
- **Migrations run in the pod before the service,** with their own settings. A Helm hook would run them before the database exists, which is installed by the same chart.

### Secrets stay out

The charts name a Secret and the keys in it. Whoever installs them creates it. Images are not in the charts either: `values-local.yaml` has the ones built on the laptop, and the branch `deploy` has the published ones. Without an image, Helm stops.

### The charts are compared with Compose

`deploy/tests/test_helm.py` renders the charts and fails if an image, port, setting, memory limit or migration differs from Compose. It also checks the network rules against the addresses in the settings, in both directions.

## What was checked

The charts ran on k3d (Kubernetes 1.35) on the laptop, in a namespace that enforces the `restricted` standard, with a throwaway Postgres and Toxiproxy beside them:

- **They start.** The three services were ready 10 seconds after their pods were created, and a purchase went through all of them.
- **The network rules hold.** Every call that a chart names worked. All others were refused, among them the storefront calling the payments service or the database, a pod that no chart names, Kubernetes itself, and the internet.
- **An outage stays visible.** With the database cut off, the orders pod stayed in service, answered with errors and logged them. Purchases worked again as soon as the database was back.
- **An update loses no request.** Orders and payments were replaced three times under constant purchases, and none failed. Without the 5 seconds that a pod keeps answering after it is told to stop, 5 failed in two rounds.
- **A user's name is refused.** An image from before ADR 0087 did not start: "image has non-numeric user (correlator), cannot verify user is non-root".

The cluster took about 1 GB of memory, the shop included.

25 mistakes were planted in the charts and in Compose, one at a time, such as a writable file system, a caller that is not let in, or a setting that only Compose has. The tests caught all of them.

## Consequences

- **A new setting goes into both** Compose and the chart. The test says so if one is forgotten.
- **A new call between services needs two lines:** `to` in the caller's chart, `from` in the other's.
- **A chart cannot be installed alone,** since the library is packed into the umbrella.
- **A change to a chart does not start the end-to-end test,** which runs Compose.

## Alternatives considered

- **Plain copies of the YAML in each chart:** nothing to learn, and nine places to forget.
- **Kustomize:** simpler for small differences between environments, but it cannot check settings or refuse a missing image, and Phase 11's Argo CD plan is built on charts.
- **A ready-made general chart** (such as bjw-s' app-template): less to write, far more options than needed, and somebody else's defaults to explain.
