# 96. What checks the charts

- **Status:** Accepted. Follows [ADR 0088](0088-helm-charts.md) to [ADR 0094](0094-the-cluster-on-the-laptop.md), and adds the charts to the scan of [ADR 0084](0084-security-scans.md).
- **Date:** 2026-12-29

## Context

`deploy/tests/test_helm.py` compares the charts with `docker-compose.yml`, on every pull request that changes either. It knows what we meant, but it does not know Kubernetes. A misspelt field passes it, and so does a kind of object that newer versions no longer have. Such a mistake shows only when somebody installs the chart. The cluster is a laptop's, so CI never does.

The scan for unsafe settings did not see the charts either. Trivy can render a chart, but ours need the library packed into them first, and git does not have the packed file. So it looked at the Dockerfiles only.

The plan names three tools: `helm lint`, kubeconform and chart-testing.

## Decision

**A real Kubernetes API reads every chart.** `deploy/tests/test_charts_on_kubernetes.py` starts k3s in a container, in the version of the laptop's cluster, without the part that runs pods. It sends everything that Helm renders and asks what would happen (a dry run), so nothing is made. Two questions for each chart:

- **Does Kubernetes take it?** Unknown fields fail, and so does any warning.
- **May its pods start?** Each workload's pod is sent by itself to its own namespace, with that namespace's rules. Kubernetes takes a workload that asks for too much, refuses its pods later, and tells nobody.

**Trivy gets the charts as Helm renders them.** `scripts/scan.py config` renders each one in a temporary folder, once as on the laptop and once more with each other file of settings, such as `values-prod.yaml`. Something high or critical fails the pull request, as in a Dockerfile.

**`helm lint --strict` runs on every chart**, for the chart's own description.

**kubeconform and chart-testing are left out.** See the alternatives.

### Planted mistakes

Twelve mistakes were planted in copies of the charts, one at a time, and every check was asked about each. ✓ means it noticed.

| Mistake                                   | Compared with Compose | `helm lint` | Kubernetes | Trivy |
| ----------------------------------------- | :-------------------: | :---------: | :--------: | :---: |
| A misspelt field                          |                       |             |     ✓      |       |
| A kind of object that is gone             |                       |             |     ✓      |       |
| A word where a number belongs             |           ✓           |             |     ✓      |       |
| A name with a capital letter              |           ✓           |             |     ✓      |       |
| A port above 65535                        |           ✓           |             |     ✓      |       |
| Labels that the workload's own rule lacks |           ✓           |             |     ✓      |       |
| A folder mounted that is not there        |           ✓           |             |     ✓      |       |
| Memory in thousandths of a byte           |           ✓           |             |     ✓      |       |
| The same setting twice                    |           ✓           |             |     ✓      |       |
| A container that may gain rights          |           ✓           |             |     ✓      |       |
| A pod that may run as root                |           ✓           |             |     ✓      |       |
| A container that may change its own files |           ✓           |             |            |   ✓   |

`helm lint` noticed none of them. It did notice a `Chart.yaml` without `apiVersion`, which Helm renders without a word. That is worth its one second, but it does not say that a chart is right.

The checks prove themselves on every run too: three mistakes are sent to Kubernetes and one unsafe chart to Trivy, and each must be refused.

## Consequences

- **Nothing was wrong.** Kubernetes takes all four charts and lets every pod start, and Trivy finds nothing high or critical in them.
- **The tests take 24 s**, most of it k3s starting. They need Docker and Helm, which GitHub's machines have.
- **A new version of Kubernetes is tried by changing one line,** `KUBERNETES` in `scripts/k8s.py`. The cluster and these tests both use it.
- **A new chart or `values-<name>.yaml` cannot be forgotten:** the tests and the scan look for them.
- **They say that a chart can be installed, not that it works.** Whether the services find each other shows only in a cluster, with `task k8s:up`.

## Alternatives considered

- **kubeconform:** compares the charts with published lists of Kubernetes' fields and their types. It is quicker, and needs no Docker. But names, ports, labels that do not match and a namespace's rules are not in those lists, and the lists are one more thing to download. The real API knows all of it, and its image was here already for the chaos controller's test.
- **chart-testing:** for repositories that publish charts. It checks that a changed chart has a new version, and installs it in a cluster. Ours are installed from this repository and never published.
- **Installing the charts in CI** (k3d on GitHub's machine): the only one that would show that it all works. On the laptop that takes 6 to 14 minutes and several GB. The end-to-end tests already do this in Compose, for the same images.
- **Trivy on the charts themselves,** with the packed library in git: a copy that is out of date as soon as somebody edits the library.
