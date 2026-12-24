# 86. Merging needs one check, `ci`, and CodeQL's findings are part of it

- **Status:** Accepted. Settles what [ADR 0081](0081-ci-runs-what-a-change-can-affect.md) and [ADR 0084](0084-security-scans.md) left to task 9.6.
- **Date:** 2026-12-24

## Context

Since Phase 0, `main` takes only pull requests on which `lint` and `test` passed, for administrators too. The jobs that came later were not in that rule. A pull request with a failed end-to-end test, image build, quality gate or security scan could be merged.

Requiring each of them by name does not work well. The list is kept by hand in the repository's settings, where no test sees it. And most jobs are skipped when a change cannot affect them, which GitHub counts as passed.

CodeQL's findings are a case of their own. The job `codeql` passes when CodeQL could run, whatever it found. What it found is in another check, `CodeQL`, which GitHub adds. That one cannot be required, for two reasons:

- **It is missing when no code changed.** A pull request with only a page would wait for it for ever, and so would release-please's.
- **It counts as passed too early.** After the first of the four languages it ends as "neutral", which GitHub accepts for a required check. It changes only when another language brings a finding.

## Decision

**`main` requires one check: `ci`.** It waits for every other job and fails if one failed or was cancelled. A test fails if a new job is not in its list (ADR 0081), so the list is now in the code. The other rules stay: a pull request that is up to date with `main`, a linear history, no exception for administrators.

**A job `code` in `security.yml` brings in CodeQL's findings.** It runs after `codeql` on a pull request (`scripts/scan.py code`):

1. It asks GitHub until it has the analyses of the commit being merged, from all four languages, and the findings of each analysis that has any. After two minutes without them it fails.
2. It fails on a finding that is serious and that `main` does not have yet. Serious is what GitHub's own check takes: a security finding rated high or critical, or another one that is an error. The rest is counted, not failed.

A finding that is wrong is dismissed on its page on GitHub, with a reason. The job passes when it is run again.

## What was checked

- **A planted mistake fails.** A commit that logged a password got a red `code` on GitHub, with the rule, the file and the line on the run's page. GitHub's own check stood at "neutral" for 11 seconds until then, between the first analysis and Python's.
- **A dismissed finding passes.** The planted one was dismissed, the command passed, and it was opened again.
- **A failed scan makes `ci` fail.** It did on the planted mistakes of ADR 0084. Without a green `ci`, GitHub says that the pull request is blocked.

19 mistakes were planted in the script and the workflows, one at a time, such as not waiting for the last language, reading the previous push's findings, or a finding that does not fail. The tests caught all of them.

## Consequences

- **A red run cannot be merged,** whichever job failed. That includes a flaky one: it is run again, or fixed.
- **A finding that `main` already has does not stop other pull requests,** for example after CodeQL learns a new rule. It is on the Security page, where somebody has to look.
- **A pull request can change what checks it.** Its own version of `ci.yml` runs, so one that empties the job `ci` would pass. Nothing in GitHub's free settings prevents that without a second person who has to approve. For a project of one, reading the change is the protection.
- **`ci` is a name that must stay.** If the job is renamed, every pull request waits for a check that never comes, until the setting is changed too.

## Alternatives considered

- **Requiring `ci` and `CodeQL`:** no code to write. But CodeQL would have to run on every pull request, pages too, and its check could still count as passed too early.
- **GitHub's rule "require code scanning results":** made for this, but it also waits for an analysis of every pull request.
- **Reading CodeQL's result file in its own job:** no waiting. But the file does not know which findings were dismissed, or which `main` already has.
- **Requiring every job by name:** a list in the settings that nobody tests.
