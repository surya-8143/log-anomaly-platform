# What is deployed

`images.json` names the images that `release.yml` published last, and the commit of `main` they were
built from. `argocd` is what Argo CD installs with them, from the same commit. The workflow
writes this branch: one commit for each release, nothing else.

To go back to an earlier release, revert the commit here. The next merge to `main` publishes
new images and lists those.

How it works: [ADR 0085](https://github.com/surya-8143/log-anomaly-platform/blob/main/docs/adr/0085-signed-images.md),
[ADR 0099](https://github.com/surya-8143/log-anomaly-platform/blob/main/docs/adr/0099-argo-cd.md).
