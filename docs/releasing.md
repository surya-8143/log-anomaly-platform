# Releases and published images

What happens after a merge, and how to use, check and roll back what is published. The reasons are in [ADR 0085](adr/0085-signed-images.md).

**In short:** every merge to `main` that passes CI publishes 11 images, signed, for amd64 and arm64. You do nothing. The branch [`deploy`](https://github.com/surya-8143/log-anomaly-platform/tree/deploy) says which are current.

## After a merge

1. CI runs everything on `main`, about 13 minutes.
2. The workflow `release` builds, scans, publishes and signs the images, about 5 minutes. Its summary page lists them.
3. It writes the list to `images.json` on the branch `deploy`.

Every Monday it builds the current commit again, so that the images get the latest fixes of their Linux packages. To do that at another time: Actions, `release`, Run workflow.

## Check that an image is ours

```
task release:verify
```

It reads the current list and checks each signature: made by this repository's `release.yml`, on `main`, and nowhere else. It takes half a minute, and needs Docker but no account. The first run downloads cosign (68 MB).

`verify.yml` does the same on GitHub every Wednesday, and by hand (Actions, verify, Run workflow).

To see what is inside an image, such as when a new vulnerability is in the news:

```
task release:contents -- detector
```

It lists every package with its version, from the SBOM that was signed when the image was built.

## Make a version

release-please keeps a pull request open, "chore(main): release X.Y.Z", with the changelog since the last version. When you want that version:

1. Open it and click **Approve workflows to run**: GitHub does not run CI by itself on a bot's pull request.
2. When it is green, merge it.

The workflow then makes the tag and the GitHub release, and gives the images of that commit the version as a second tag, such as `detector:v0.1.0`.

The next number comes from the commit titles: `feat:` raises the second one, `fix:` the third. A breaking change (`feat!:`) raises the second one too, until 1.0.0.

## Go back to an earlier release

Revert the last commit on the branch `deploy`. The images it lists are still published, so nothing has to be built. The next merge to `main` publishes new images and lists those, so fix or revert the cause on `main` as well.

## When the workflow fails

- **`build`, "Known vulnerabilities":** a package has a new serious vulnerability with a fix. Nothing was published. See [the security scans](testing.md#the-security-scans).
- **`build`, "Push, each with a signed list of its contents":** GitHub's registry refused an upload three times in a minute and a half; the log has each answer. Nothing is listed yet. Run the workflow's failed jobs again, later if it is GitHub's own trouble ([status](https://www.githubstatus.com)).
- **`publish`:** the images may be on GHCR, but they are not listed, so nothing uses them. Running the workflow's failed jobs again is safe.
- **`changelog`:** the images are published and listed. Only the version's pull request is out of date, and the next merge brings it up to date.
