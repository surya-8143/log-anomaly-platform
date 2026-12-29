# 99. Argo CD installs what is published

- **Status:** Accepted. Follows [ADR 0088](0088-helm-charts.md) and [ADR 0097](0097-the-machine-at-oracle.md). Changes what a release writes in [ADR 0085](0085-signed-images.md).
- **Date:** 2026-12-29

## Context

On the laptop, `task k8s:up` installs the charts. On the server nobody should have to type anything after a merge, and what runs there should be what the repository says, not what somebody changed by hand at night.

Every merge already publishes images, and the branch `deploy` lists them with their commit. The plan has Argo CD take the charts from `main` and the images from that branch. After a merge the two are not the same commit for about 25 minutes: `main` is ahead until its tests have passed and the images are built. A chart could then ask an old image for something it does not know.

## Decision

**Argo CD runs in the cluster and installs one commit: the one whose images are published.** The branch `deploy` says which. Charts and images always fit together, and both have passed all tests.

**One entry makes the others** (the "app of apps"). The owner gives Argo CD `deploy/argocd/root.yaml` once. It reads a small chart, `deploy/argocd`, which makes:

| Entry                                            | Installs                                                                   |
| ------------------------------------------------ | -------------------------------------------------------------------------- |
| `shop`, `platform`, `collector`, `observability` | The chart of that name in `deploy/helm`, in the namespace of that name     |
| `cluster`                                        | `deploy/k8s`: the namespaces, the way in from the internet, Argo CD itself |

**Each release puts a copy of `deploy/argocd` on the branch `deploy`,** next to the list of images. The first version of the root read the chart from `main` and the list from `deploy`. Argo CD refuses that: settings may come from another branch only if it is another repository. ADR 0085 had assumed otherwise. Now the branch has everything, from one commit, and a step back takes all of it back.

**Nothing that disappears from git takes a database along.** If a chart is no longer listed, Argo CD stops looking after it, but what it installed stays. Namespaces are never deleted.

**It may do little.** The four charts may make only the kinds of things that they have today, only in their own namespaces, and only from this repository.

**k3s installs Argo CD,** from its chart in a fixed version (`deploy/k8s/argocd.yaml`). So nobody needs Helm on the server, and a newer version is one line in a pull request. Four of its parts run: they use 235 MB together. Its page is reached through SSH only.

### Tried on the laptop

In a cluster of its own, with this repository on GitHub and a branch written by the release script:

- It installed everything by itself, with two of our images from the public registry. All was healthy once MLflow had its models, which it is given by hand.
- **Changed by hand:** a service stopped, another one and a network rule deleted, and Grafana's image exchanged. All four were put back within 3 seconds.
- **A new release** was noticed after 1 minute 39. It looks every two to three minutes.
- **A step back** (one commit undone on the branch) took 7 seconds from when it looked.
- **A release that forgot two charts,** `platform` among them: all pods and disks stayed, and the next complete release took over the same database.
- **Three things that are not allowed** were refused: another repository, another namespace, and a kind that no chart has.

### What the tests check

`test_argocd.py` renders the entries and then each chart exactly as its entry says: every image of ours must be a listed one. `test_charts_on_kubernetes.py` asks a real Kubernetes whether it takes them, with Argo CD's own chart in our version. 34 mistakes were planted, one at a time. One was missed at first, an entry made before its project, and has a test now.

## Consequences

- **Whoever may push to `deploy` or `main` decides what runs on the server.** Images are named by their digest, but nothing on the server checks their signatures yet, as ADR 0085 asked. That is still to be done.
- **A merge reaches the server about 25 minutes later,** after CI, the release and Argo CD's next look.
- **What is changed by hand is gone in seconds.** To try something on the server, automatic sync has to be switched off for that entry first.
- **A chart that needs a new kind of thing** also needs a line in `deploy/argocd/templates/projects.yaml`. A test says so.
- **A chart that is taken out for good** has to be deleted by hand on the server.
- **Argo CD can do anything in the cluster,** since it installs k3s's own settings too. Its limits are for mistakes in the charts, not for somebody who has its password.

## Alternatives considered

- **A push from GitHub Actions** (`helm upgrade` after a release): no program on the server. But GitHub would need a key to the cluster, whose port is closed, and nobody would notice a change by hand.
- **Flux:** does the same, without a page to look at. The plan names Argo CD.
- **ApplicationSet,** Argo CD's own generator: it can read the list by itself, without the copy on the branch. It is one more part to run, for five entries that never change.
- **Argo CD without its server and page** ("core"): 30 MB less, and nothing to log in to. Then the page needs a 270 MB program on the laptop.
- **Finished manifests on the branch** instead of charts: one could read exactly what runs. The release would have to render them, and the diff of each release would be long.
