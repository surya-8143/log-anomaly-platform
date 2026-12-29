# 100. The server's passwords are in the repository, encrypted

- **Status:** Accepted. Follows [ADR 0094](0094-the-cluster-on-the-laptop.md) and [ADR 0099](0099-argo-cd.md). Adds one exception to the search for passwords in [ADR 0084](0084-security-scans.md).
- **Date:** 2026-12-29

## Context

Argo CD installs what is in this repository, and the repository is public. The programs also need passwords: for three databases, for the admin's sign-in, for the key that signs sessions. On the laptop `task k8s:up` takes them from `.env`. On the server something else has to bring them.

## Decision

**The passwords are in the repository, encrypted, and only the server can read them** ([Sealed Secrets](https://github.com/bitnami/sealed-secrets)). A small program in the cluster makes a pair of keys. The public one encrypts, and anyone may have it. The other one decrypts, and never leaves the cluster.

The owner runs `task server:seal`. It asks the server for the public key, encrypts each password on the laptop, and writes `deploy/sealed/shop.yaml` and `platform.yaml`. After a merge Argo CD gives these files to the cluster, where they become the Secrets that the pods read.

**The passwords themselves are in one file on the laptop,** `.env.server`, which git ignores. The first command makes it with random passwords, other ones than the laptop's. The owner adds the server's address and a password for the dashboard.

**A file works in one place only.** Its name and its namespace are part of the encryption. Somebody who copies a value into a file of their own, to have it decrypted where they can read it, gets nothing.

**The key is not backed up.** If the machine is lost, the owner seals again for the new one: `.env.server` still has everything. A second copy of the key would open every password in a public repository, for ever.

**The owner's commands go through SSH** (`scripts/server.py`): `install`, `seal`, `models` and `open`. The cluster's own login stays on the server, and its port stays closed.

**The search for passwords in git** (gitleaks) took the encrypted ones for real ones and refused the commit. It now lets a value pass if it is in `deploy/sealed` and is as long as an encrypted one. A plain password written there by mistake is still found.

### Tried on the laptop

A new cluster, with the real commands. Only SSH was replaced.

- **Order:** first Argo CD, then the passwords. The programs that need one waited, and ran within 40 seconds of its coming, the detector once it had its models.
- **A mistake that no test had seen:** Argo CD refused the entry for the passwords, because it named no namespace. Every entry is now compared with what its project allows.
- **Copied** under another name, and into another namespace: neither could be decrypted.
- **The key deleted,** as if the machine were new: the programs went on, since what was decrypted stays. After sealing again all was in order.
- **Another password for the dashboard:** in the cluster 8 seconds after Argo CD looked. The old one worked until the API was started again.
- **Memory:** 28 MB.

### What the tests check

`test_server.py` plays SSH and kubeseal: no password may be in a command or in a message, none may come from the laptop's `.env`, and if one cannot be encrypted no file changes. `test_argocd.py` compares the encrypted files with what the pods ask for. `test_charts_on_kubernetes.py` asks a real Kubernetes whether it takes them. 35 mistakes were planted. One was missed at first, and is noticed now.

## Consequences

- **A changed password needs a merge and a restart** of the programs that read it ([guide](../oracle.md)). Those of the databases must not be changed this way: a database keeps the first one it was given.
- **What was once committed stays in the history.** Whoever gets into the server later can decrypt the old files too. After a break-in, change the passwords, not only the key.
- **`.env.server` is the only readable copy.** The guide asks the owner to keep another in a password manager.
- **Each run of `task server:seal` changes every line,** also for a password that is the same, so a pull request does not show which one is new.
- **The key is replaced every 30 days,** by the program itself. It keeps the old ones, so nothing has to be done.

## Alternatives considered

- **Passwords given by hand through SSH,** as on the laptop: nothing in public, and no extra program. But then the repository does not say what the server needs, and nothing notices if one is missing.
- **SOPS,** which encrypts files too: Argo CD needs a plugin for it, and the key would be in Argo CD, which reads whatever is pushed.
- **Oracle's vault:** nothing in the repository. It needs an extra program in the cluster with rights at Oracle, and a move to another provider would start with the passwords.
