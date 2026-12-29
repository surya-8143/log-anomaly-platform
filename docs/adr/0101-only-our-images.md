# 101. The server runs only images that our release signed

- **Status:** Accepted. Does what [ADR 0085](0085-signed-images.md) asked for, on the server of [ADR 0099](0099-argo-cd.md).
- **Date:** 2026-12-29

## Context

Every release signs its images ([ADR 0085](0085-signed-images.md)), and so far nobody checked that on the server. Kubernetes starts whatever it is told to: also a foreign image, one of ours that another branch built, or one with a typing error in its name.

## Decision

**Before anything starts in one of our four namespaces, Kubernetes asks [Kyverno](https://kyverno.io/).** It allows two kinds of images:

- **Ours:** signed by `release.yml` on `main`, and named by their digest. A tag could be moved after the check.
- **Seven of other people,** such as Postgres and Grafana, each named with its version. ([ADR 0102](0102-nightly-backups.md) adds an eighth.)

Everything else is refused, whatever its name. The rule is one file, `deploy/policy/images.yaml`. There is no key in it: Kyverno looks into Sigstore's public log, as `task release:verify` does.

**The rule comes before the programs.** `task server:install` waits until Kyverno has understood it, and only then lets Argo CD install the charts. From then on Argo CD looks after the rule as well, and puts it back if somebody deletes it.

**If Kyverno does not answer, nothing new starts.** What runs goes on running.

**Only the part of Kyverno that checks is installed,** from its chart in a fixed version (`deploy/k8s/kyverno.yaml`). The three others write reports, change things or delete things, which nobody needs here.

### Two gaps that the trial found

- **A list of contents passed as a signature.** The workflow also signs an SBOM for each image, and Kyverno's usual check takes any statement of the right signer. The rule now asks for the statement that `cosign sign` writes.
- **`kubectl debug` got past the check.** It adds a container to a pod that runs already, which Kubernetes counts as something of its own. The rule names it now.

### Tried on the laptop

First Kyverno alone, then a new cluster with the real `server:install`. Only SSH was replaced.

- **All 20 programs of our charts were allowed,** with the 10 published images.
- **16 attempts went as wanted.** Refused were, for example, an image of our own from another branch, a real one without its digest, our name with somebody else's digest, and a foreign image hidden in the second container.
- **A release with a Grafana that is not listed:** Argo CD showed the refusal, and the old Grafana went on. With chart and list changed together, the new one ran after 18 seconds.
- **The rule deleted by hand, then Kyverno's entry in Kubernetes:** each was back after 1 second.
- **Kyverno gone after a crash:** nothing new started, and what ran went on, also when a container was started again. After a restart of the whole machine everything was back within 109 seconds.
- **All 20 programs at once, with nothing remembered:** 29.5 seconds, and 1.5 the second time. Kyverno fetches Sigstore's keys anew for each image, one after the other.
- **Memory:** 75 to 142 MB.

### What the tests check

`test_argocd.py` compares the signer with the one that the release itself asks for, and the seven names with what the charts really use. `test_server.py` checks the order of the installation. `test_charts_on_kubernetes.py` asks a real Kubernetes whether the rule is valid. 43 mistakes were planted, and all were noticed. Whether Kyverno understands the rule as we do, only a trial can tell: no test starts it.

## Consequences

- **A new image of other people needs a line in the rule,** in the same pull request as the chart. So does a new version. A test says so.
- **Whoever may push to the branch `deploy` can also change the rule,** because it comes the same way. This protects against a wrong image in a chart or in the list, and against somebody who can start things in our namespaces. It does not protect against somebody who gets into the repository.
- **The seven others are trusted by their version.** Whoever can move that tag at Docker Hub can change what is fetched.
- **A program can only start if GitHub's registry and Sigstore answer,** unless Kyverno has seen the image within the last hour. Otherwise Kubernetes tries again by itself.
- **30 seconds is the most that Kubernetes waits.** The first installation comes close to that. If a program is refused for this reason, the next try goes on where the last one stopped, because results are remembered.
- **There is a switch for emergencies.** Without a running copy Kyverno takes its check away, and everything may start ([guide](../oracle.md)). To remove Kyverno for good, remove the rule first.
- **It was not tried on ARM,** the server's processor. Its images are published for it.

## Alternatives considered

- **Sigstore's policy-controller:** made for this one purpose. Its documentation describes the new form of signatures, which cosign 3 writes, only for attestations.
- **A check in containerd,** before it unpacks an image: no program in the cluster. It needs a program and settings on the machine itself, and nobody would see in Argo CD why something does not start.
- **A check in the release only,** as before: it says that the listed images are ours, not that the listed ones are those that run.
- **Sigstore's keys in the rule,** instead of fetching them: the check would take a second. But they change now and then, and on that day nothing would start.
