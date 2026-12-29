# 85. Every merge publishes signed images, and a branch says which are current

- **Status:** Accepted. Follows [ADR 0081](0081-ci-runs-what-a-change-can-affect.md) and [ADR 0084](0084-security-scans.md). [ADR 0099](0099-argo-cd.md): each release also puts `deploy/argocd` on the branch `deploy`, because Argo CD cannot take a chart from one branch of a repository and its settings from another.
- **Date:** 2026-12-24

## Context

Merging has only changed the code on GitHub so far. Phase 11 runs the platform on a free Oracle server, which has arm64 processors, and Argo CD there must find images to run and know which ones.

Task 9.5 asks for images for amd64 and arm64 on GHCR, named after their commit, with an SBOM (a list of everything inside) and a cosign signature. It also asks for a bot commit that moves the image tags in `deploy/`, and for a changelog by release-please.

Two rules limit how. `main` takes changes only through pull requests, for administrators too. And nothing may cost money or need a token that somebody has to keep.

## Decision

`release.yml` runs when CI has passed on `main`. The work is in `scripts/release.py`.

| Job         | Does                                                                                                              | May write                         |
| ----------- | ----------------------------------------------------------------------------------------------------------------- | --------------------------------- |
| `build`     | On a machine of each processor: builds the 10 images, scans them, pushes them, and attaches a signed SBOM to each | Packages                          |
| `publish`   | Joins the two processors' images under one name, signs it, verifies everything, and writes the list               | Packages, and the branch `deploy` |
| `changelog` | release-please updates its pull request with the next version, or makes the release if that was just merged       | Pull requests, tags, releases     |
| `version`   | After a release: gives the images of that commit the version as a second tag                                      | Packages                          |

### Names

An image is `ghcr.io/surya-8143/log-anomaly-platform/<service>:<commit>`. The tag says which code it is, the digest which build. The list names both, so a deployment gets exactly what was verified. There is no `latest`: nobody could say later what it was.

### The list is on a branch of its own

`images.json` on the branch `deploy` has the images, their commit and the run that made them. Each release is one commit, and nothing else is on the branch.

The plan had the bot commit to `deploy/` on `main`. For that, the bot would need a key that skips `main`'s protection. Or it would open a second pull request after every merge, with 13 minutes of CI each. A separate branch needs neither, and a rollback is the revert of one commit. Argo CD can take a chart from one branch and its values from another.

### Signatures without a key

cosign asks GitHub for proof of which workflow is running, and Sigstore signs for that. So the signature says "`release.yml`, on `main`, in this repository", and no key can leak. The entry in Sigstore's public log names the repository and the workflow, which are public anyway.

`publish` verifies every signature and SBOM before it writes the list. `task release:verify` does the same on any machine with Docker, without an account.

### Built where it will run

arm64 images are built on GitHub's arm64 machines, which are free for public repositories. Emulating the processor on an amd64 machine takes many times longer. CI now builds the images on both for every pull request too. On arm64 it also starts the shop, the API and the dashboard, and loads the code of the other services, since the end-to-end test runs on amd64 only.

### Updates of published images

ADR 0084 left open how a published image gets the fixes of its Linux packages. Every Monday `release.yml` builds the listed commit again. The code is the same, the packages are up to date, and the list gets the new digests.

### Versions

One version for the whole project, from 0.1.0, as the services are only ever released together. release-please writes `CHANGELOG.md` from the commit titles and keeps one pull request open. Merging it makes the release. GitHub starts CI on a bot's pull request only after a person clicks "Approve workflows to run" ([since June 2026](https://github.blog/changelog/2026-06-11-bot-created-pull-requests-can-run-workflows-if-approved/)), so no personal token is needed.

## What was checked

The workflow was run from its branch before the merge, on the real registry. It took under 5 minutes: 3 to build, scan and push the 10 images, on both processors at once, and 1 to join, sign and verify them.

- **A stranger can check them.** On a machine that was not signed in, `verify` took 25 seconds for all 10 images, and the detector's image ran.
- **Another branch cannot publish in our name.** The trial's images were signed by the same workflow on another branch, and the real rule refused them, naming both.
- **The trial found two mistakes.** The images could not carry the notes planned for them, which the tag makes unnecessary. And release-please would have begun at 1.0.0.

16 mistakes were planted in the script and the workflow, one at a time, such as listing before verifying, publishing after a failed CI run, or accepting another branch's signature. The tests caught all of them.

## Consequences

- **Any commit of `main` that passed CI can be deployed,** and going back is one revert.
- **A merge that changes only a page publishes images too.** Otherwise the list would name a commit that is not `main`'s, and one would have to know why.
- **Nothing is deleted.** GHCR is free for public images. If that changes, GitHub gives a month's notice, and old images can go then.
- **A new image is public from its first push.** GitHub's documentation says that a package begins as private, but all 10 of ours, pushed by a public repository's workflow, could be read at once. So nothing may be in an image that is not in the repository.
- **Two sets of trial images stay on GHCR.** They are not listed, and `verify` refuses them.
- **The bot can write to `deploy`,** and so can anyone who may push to the repository. That branch decides what runs. The server checks the signatures as well ([ADR 0101](0101-only-our-images.md)).
- **cosign and release-please are pinned** like the scanners and Actions. Dependabot moves release-please's pin, cosign's is moved by hand.

## Alternatives considered

- **A job in `ci.yml`:** one run to look at. But that workflow may only read, and a newer push stops it, which must not happen halfway through a release.
- **Publishing only the images that changed:** less to store, but then the list mixes commits, and a rollback has to work out which.
- **GitHub's own attestations** (`actions/attest`): less to write. They are checked with GitHub's tool, while cosign's can be checked by the tools that guard a Kubernetes cluster.
- **Signing with a key of our own:** it would have to be stored, renewed and protected.
- **GitHub's generated release notes instead of release-please:** no bot, but no changelog in the repository, and versions chosen by hand.
