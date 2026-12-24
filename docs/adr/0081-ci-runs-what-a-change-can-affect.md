# 81. CI runs what a change can affect, worked out from the code's imports

- **Status:** Accepted
- **Date:** 2026-12-24

## Context

Task 9.1 asks for path filters for each component. Until now every pull request ran everything: a corrected word in a page waited 16 minutes for the end-to-end tests.

The usual filter is a list in the workflow: `services/detector/**` runs the detector's tests. In this repository that list would be wrong from the start. A change in the detector can fail the correlator's tests, platform-api's and `ml`'s, which all run its code. A new import adds such a link, and nothing would remind anyone to add it to the list. A filter that forgets one lets a pull request merge green, and `main` fails after it.

## Decision

**A script works out what a change can affect** (`scripts/affected.py`), in a first CI job of a few seconds. A component is affected when its tests could see the change:

- **A file of its own.**
- **A file that it or its tests import,** through other components too. The imports are read from the code each time (Python's `ast`), so there is no list to keep. A component's source counts as one. A test file counts by itself: `ingestor_testing.py` is used by four other components, `test_store.py` beside it by none.
- **A file read by its path,** which no import shows, such as the message schemas. These few are declared (`READS`), and a test fails when Python code joins another component's folder to a path and does not say so.

**What it cannot place affects everything:** the lock files, `docker-compose.yml`, `conftest.py`, the workflow, a new component, a module that is gone. The mistake we can afford is to run too much.

**`main` always runs everything.** If a link is missing after all, the merge shows it within minutes, not weeks.

**Which jobs run:**

| Job                      | On a pull request                                                                         |
| ------------------------ | ----------------------------------------------------------------------------------------- |
| `lint`                   | Always, all of it: two minutes, and types cross components                                |
| `test`                   | The affected components, with their coverage floors ([ADR 0080](0080-coverage-floors.md)) |
| `test (ml, Python 3.13)` | When `ml` is affected                                                                     |
| `images`                 | When something the images are built from changed, tests aside                             |
| `e2e`                    | When something the running stack is made of changed, or the end-to-end tests themselves   |
| `ci`                     | Always, last: whether every job that ran passed                                           |

**One last job, `ci`, gives the answer.** GitHub counts a skipped job as passed. If `affected` itself failed, `test` would be skipped, and a pull request that tested nothing would look green. `ci` waits for every job and fails when one failed or was cancelled. A test fails if a new job is missing from its list. Task 9.6 makes it the required check.

**The run's summary page** has two tables: each affected component with the file that affects it, and each one's coverage against its floor.

`task affected` prints the same on the laptop, for a branch compared with `origin/main`.

## Is the graph right?

It was checked against what the tests really do, not only against made-up cases:

- **Code they ran.** The coverage data of a full run says which test ran each line. No component's tests ran another's code that the graph does not reach, in 15,682 pairs of a test and a file. One pair looked like it, and is no link: `deploy`'s tests ran `py-common`'s log format, left set up by another service's test in the same process.
  - **Files they opened.** One run of all the Python tests recorded every file of the repository each one opened. In 30 cases a component's tests opened a file of another; the script names that component for all of them. This does not see what a child process or a container reads: the MLflow image, the only such case found by reading the code, is declared.
- **Planted bugs:** 14 in the scripts and the workflow, each caught by a test.

## Consequences

- **A page or a plan runs `lint` alone.** The dashboard's or the Go service's own code runs its tests, the images and the end-to-end tests; their tests alone, only those.
- **`py-common` still runs almost everything,** as it should: every service is built on it.
- **`libs/py-common` runs for every change in `services/`.** Its test of `contracts/parties.json` scans every service for who builds and who reads each message (ADR 0078). It takes seconds.
- **The slow job is still slow.** A change to a service's code runs the end-to-end tests, about 16 minutes. Task 9.2 looks at that.
- **A TypeScript or Go file's imports are not read.** Those components import nothing of another but the generated contracts, which is declared.

## Alternatives considered

- **`paths:` filters on whole workflows:** a required check that never starts leaves the pull request waiting for ever, and it is the hand-kept list again.
- **`dorny/paths-filter`:** a well-known action for such lists. The list is the problem; the matching is one line of `git diff`. It would also be one more outside program with access to the repository's checkout.
- **Turborepo, Nx, Bazel or Pants:** they know the graph, and cache as well. They want to run every tool themselves, in three languages, for a repository whose full run takes 13 minutes.
- **`pytest-testmon`:** picks single tests by the lines they ran before. It needs its database carried from run to run, sees nothing outside Python, and would skip tests by a record that can be stale.
