# 84. Security scans that fail the pull request, by scanners that can reach nothing

- **Status:** Accepted. Adds the job `security` to [ADR 0081](0081-ci-runs-what-a-change-can-affect.md)'s run. Since [ADR 0086](0086-one-required-check.md), CodeQL's findings fail a pull request too. Since [ADR 0096](0096-what-checks-the-charts.md), Trivy also reads the Helm charts.
- **Date:** 2026-12-24

## Context

Task 9.4 asks for CodeQL, Trivy and gitleaks, and for every third-party Action to be pinned to a commit.

Until now only the commit hook looked for secrets, on the laptop. Nothing looked at what the images hold. The first scan found high-rated vulnerabilities with a published fix in 8 of the 10 images: 18 in each Python service, 25 in the storefront, 9 in the dashboard. None was in the project's own packages. They were in the Linux packages of the base images, and in npm, which comes with Node's image and which the running storefront does not use.

A scanner is itself a risk. On 2026-03-19 an attacker moved the version tags of Trivy's two GitHub Actions to code that stole the secrets of every workflow using them. Three days later there were malicious Trivy images on Docker Hub ([advisory](https://github.com/advisories/GHSA-69fq-xp46-6x23), [Aqua's account](https://www.aquasec.com/blog/trivy-supply-chain-attack/)). Whoever had pinned a commit was not affected.

## Decision

### What is scanned

| Job       | Looks for                                                  | With     | On a pull request                |
| --------- | ---------------------------------------------------------- | -------- | -------------------------------- |
| `codeql`  | Unsafe code: Python, TypeScript, Go and the workflows      | CodeQL   | When any component is affected   |
| `secrets` | Passwords and keys in every commit, removed ones too       | gitleaks | Always                           |
| `config`  | Unsafe settings: Dockerfiles, later Kubernetes, Terraform  | Trivy    | Always                           |
| `images`  | Known vulnerabilities in the 10 images that Compose builds | Trivy    | When the images can have changed |

They are in `security.yml`, which `ci.yml` calls as its job `security`. All four also run on Mondays, because most vulnerabilities are found in what was built long before. The last three are `scripts/scan.py`, so `task security` runs them on a laptop too, in about 2 minutes.

### What fails

- **A vulnerability** rated high or critical that has a fix. One without a fix is counted, not failed: there is nothing to do but wait.
- **A setting** rated high or critical, and **any secret**.
- **A scan that saw nothing:** no package recognised in an image, no file to look at, no commit read, or a Linux version that gets no more fixes, for which nothing would ever have one.
- **CodeQL's findings** are on GitHub's Security page. A pull request that adds a serious one fails, by the job `code` ([ADR 0086](0086-one-required-check.md)).

A finding can be accepted for a while in `.trivyignore.yaml`, with a reason and a date. After the date it fails again. The file is empty today, and a test refuses an entry without either.

### What a scanner can reach

The scanners run as containers, pinned by digest. A container has no network, no rights, no token and no access to Docker, and it gets only what it scans, never `.env`. Trivy needs a list of vulnerabilities, which a container that sees nothing else downloads first. So a scanner that was taken over could lie about what it found, but it could not send anything away.

CodeQL runs as an Action, since only GitHub offers it. Its job is the only one in the repository that may write: what it found.

### Pins

Every Action is pinned to a commit, with its version in a comment. Dependabot moves both, and a test fails on anything else. The scanners' digests are moved by hand, gitleaks together with the commit hook's version (a test compares them).

### Images take the updates of the day they are built

Each Dockerfile now installs what Debian or Alpine has fixed since its base image was built. The newest Node and nginx images were already behind, so a newer base image alone does not solve it.

- **nginx is left out.** Alpine has a package of the same name, and an update would replace the official build with it.
- **The storefront's image has no npm any more.** It runs `node` and nothing else.

All 10 images pass since.

## What was checked

- The scan failed on the old images and passed on the rebuilt ones. The end-to-end test runs the platform on such images.
- On GitHub, a commit with three mistakes failed three checks: the dashboard without its updates (`images`), a container running as root (`config`), and a password written to a log (`CodeQL`). Nothing else was reported, in the project's own code either. The scans take 3 minutes there, building the 10 images included.
- An exception hides its own vulnerability and no other, and stops on its date.
- gitleaks read all 113 commits and found nothing. In a throwaway repository it found a planted key that a later commit had removed.
- 14 mistakes were planted in the script and the workflows, such as a scanner with a network, a problem that passes, or a tag instead of a commit. The tests caught all of them.

## Consequences

- **A pull request can fail for something it did not cause:** a fix published that morning. It is then fixed in a pull request of its own, or accepted for a while.
- **The same commit can give a different image on another day.** Builds were not repeatable before either, as `python:3.12-slim-bookworm` is a tag that moves. What a published image holds will be in its SBOM (task 9.5).
- **On a laptop, Docker keeps the layer with the updates** until the base image changes. A fresh one needs `docker compose --profile "*" build --pull --no-cache <service>`.
- **The weekly scan looks at images built that day, not at published ones.** Those are built again every Monday ([ADR 0085](0085-signed-images.md)).
- **38 vulnerabilities rated high or critical have no fix yet:** 33 in the six images on Debian 12, 16 in MLflow's on Debian 13, 11 of them in both. Moving to Debian 13 is a change of its own.
- **Packages used only on the laptop** are in no image, so Trivy does not see them. Dependabot's alerts, now on, read the lockfiles instead. They named 6 on the first day, one of them critical: `orjson`, which only DVC uses, on this project's own files. None has a fix yet.
- **Images made by others are not scanned:** Postgres, Redpanda and its console, Toxiproxy, the OpenTelemetry Collector and k6. We cannot fix them, only take newer versions, which Dependabot proposes. It now does so for every Dockerfile too.
- **Trivy does not read Compose files,** so nothing checks `docker-compose.yml` for unsafe settings.

## Alternatives considered

- **Trivy's and gitleaks' own Actions:** less to write. But an Action runs with the workflow's rights and network, Trivy's is the one that was taken over, and gitleaks' needs a licence for organisations.
- **Failing on everything, fix or not:** every pull request would be red today, and people learn to ignore a red check.
- **A report that never fails:** nobody reads a green run's page every week.
- **Distroless base images:** far fewer packages, and no shell to look around with. It would change how all six Python images are built. The updates solve today's findings.
- **Trivy's results on GitHub's Security page:** the job would need the right to write, and the table on the run's page says the same.
