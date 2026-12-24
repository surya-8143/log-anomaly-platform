# 80. Coverage floors: each component by its own tests, and one layer for each test

- **Status:** Accepted. Changes [ADR 0022](0022-shop-tests-and-coverage.md)'s "no percentage target" for the shop; the rest of it stands.
- **Date:** 2026-12-24

## Context

Task 8.4 asks for coverage gates (Python 85 %, TypeScript 80 %, Go 80 %) and for `task test:all`: unit, integration, contract and end-to-end tests, in that order.

ADR 0022 refused a gate for the shop, for two reasons: a target rewards tests that run lines without checking anything, and one number over three tools that count differently is not one measure. It named the price: "Nothing keeps coverage from falling." Since then platform-api got a gate of its own ([ADR 0061](0061-api-tests-async-and-matrix.md)), and nothing measured the other seven Python projects, the dashboard or the load test's code.

Measured for this task, each component by its own tests:

- Every Python project was between 94.2 % and 100 % (lines and branches), Go at 95.6 % and the storefront at 99 %.
- **The dashboard was at 81 % of lines and 67 % of branches.** Two pages had no component test, two had one each, and no test drew a chart: jsdom lays nothing out, so a chart's width was always 0.
- `contracts/breaking.py`, the check CI runs on every pull request, was at 77 %: what it does when it cannot compare was untested.

The user chose floors with the map still read (not a ratchet near today's numbers, and with no exception for the shop), and tests for the dashboard's pages before its gate, which counts branches.

## Decision

**A floor for each component, by its own tests, with its own tool.** `scripts/cover.py` compares them, and CI fails when one is below:

| Language   | Floor | What must reach it                                | Tool                    |
| ---------- | ----: | ------------------------------------------------- | ----------------------- |
| Python     |  85 % | lines and branches together (coverage.py's total) | pytest-cov              |
| TypeScript |  80 % | lines, statements and branches, each              | Vitest, V8              |
| Go         |  80 % | statements                                        | `go test -coverprofile` |

This answers ADR 0022's two reasons. The floors are far below today's numbers, so no one has to write a test to reach them: they catch a component left without tests, or a large addition without any. And each tool is compared with itself; there is no total over all of them.

**Its own tests only.** platform-api's tests run every service's migrations, and `ml`'s run the correlator's core, but neither checks them. So pytest-cov records which test ran each line (`--cov-context=test`), and a component is given the lines its own test folder ran, plus those that run on import. Each test still runs once. Phase 9 will run a component's tests alone when only it changed, and its number will be the same.

**No report is a failure.** `run` deletes the old reports first, and `check` fails a component with no report, or with none of its tests in it. A gate that passes on nothing, or on last week's file, is worse than none.

**A new component cannot be forgotten.** pyproject.toml lists the Python folders measured; a test fails while a package, a Vitest workspace or a Go module of the repository has no gate. A Python file that no test imports counts as 0 %, since folders are measured, not imported packages.

**Each test has one layer,** a marker the root `conftest.py` gives: `contract`, `e2e` or `perf` if the test is marked so; else `integration` if it takes the `docker` fixture, through another fixture too; else `unit`. Nobody has to remember a marker, and "unit" has one meaning that can be checked: the whole layer passed with Docker made unreachable. Vitest's and Go's tests need no Docker, so they are all in the unit layer.

**No test sees the settings of the user's own stack.** `task` puts `.env` into the environment, and the services read their settings from there. The first full `task test:all` failed on it: a test of shop-orders without a fault token found the user's. Worse would have followed in the next layer: the correlator's tests name no webhook, so they would have posted made-up incidents to the user's Discord channel, and `ml`'s could have logged to their MLflow. Run directly, or in CI, pytest has no `.env`, so nothing had shown it. The root `conftest.py` now takes out every variable the Compose file reads, and MLflow's address, before any test is loaded; the tools' settings (cache folders, no telemetry) stay.

**`task test:cover` runs the layers in order and stops at the first that fails,** then checks the floors. CI runs it in place of `task test`. `task test:all` is `test:cover`, then `test:e2e`. `task test:cover -- detector` runs one component and shows the lines its tests leave out.

**The map is still read.** Reading it for this task:

- **Found a bug, now fixed:** on a phone, a time chart's tooltip started up to 92 px left of the chart, its time and values cut off. The timeline chart already kept its own inside.
- **Added 68 component tests** to the dashboard: the four pages, both charts (drawn, with the pointer and the keyboard), and what else had none. Among them: one signed-in user never sees what another read, only an admin can heal a fault, and Live Logs holds new lines while paused. It is at 98.5 % of lines and 90.9 % of branches.
- **Added 3 tests to `breaking.py`:** a document oasdiff cannot read stops the check instead of passing it.

Left untested on purpose:

| Where                                                                                      | Why                                                                                                                  |
| ------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------- |
| `__main__.py`, the dashboard's `main.tsx`, the storefront's `server.ts`                    | One line each, or run as their own process by other tests, which coverage in the test's process cannot see           |
| k6's scripts (`loadtest/src/api.ts`, `ingest.ts`, `journeys.ts`, `smoke.ts`, `traffic.ts`) | They run inside k6, not Node: `task shop:traffic-smoke` and `task perf` run them                                     |
| Signal handlers, and `serve` in platform-api's command line                                | The tests stop a service through the same event or server object; the containers' stops run the handlers             |
| Kafka's connection errors (`_kafka_error`, a lag that cannot be read)                      | librdkafka reports them when it chooses to; each logs one line, or stops the service as every other fatal error does |
| `logad`'s printed summaries of the HDFS steps (`ml/src/logad/cli.py`)                      | DVC runs those commands (`task ml:repro`); the functions they call are tested                                        |
| Live Logs following the scroll, the page error's Reload                                    | jsdom has neither layout nor navigation: looked at in the browser (ADR 0070)                                         |
| `contracts/generate.py` (not measured)                                                     | `task lint` runs its `--check` on the real schemas every time                                                        |

## Consequences

- **A pull request that adds a page or a module with no test can fail CI,** where before a person had to notice.
- **A floor says nothing about whether a test checks anything.** Planted bugs do: 25 in the new code and in what the new tests cover, 24 caught at first. The one missed was a request the Trace page must not send; its test ended before such a request would have been seen, and now asks directly.
- **pytest runs three times,** once a layer, and collects the tests each time (30 to 45 s on the laptop, of 20 minutes). In return a failing unit test stops the run before any container starts.
- **A full run on a busy laptop is a test of the tests.** The second one failed where CI never had: the Collector's tests wait for it by writing a probe file a second, and every probe was alike. The Collector knows a file by its first bytes, so when it started slowly and skipped the first, it skipped them all. The probes are numbered now, and the first is always there before the Collector starts, so the rare order happens every time.
- **The dashboard's exclusions are few on purpose.** Its shadcn/ui components count, though they are copied from a registry.
- **Changing a floor** is one line in `scripts/cover.py`, seen in review.
- `task shop:cover` and `task api:cover` still work; both call the new script.

## Alternatives considered

- **A ratchet, each floor at today's number:** any small change without a test fails, which is the pressure toward easy lines that ADR 0022 warned about.
- **No floor for the shop:** it would keep ADR 0022 whole, but its price as well. A floor well below the number costs the shop nothing.
- **pytest-cov's `--cov-fail-under`, and Vitest's `thresholds`:** one number for a whole run in the first, and three places to keep the numbers in all. Go has none.
- **Running pytest once for each component:** its own tests by construction, but eleven runs for each layer, each collecting and starting its own containers.
- **Codecov or Coveralls:** as in ADR 0022, an account, a token and an outside service for what a small script does.
- **Choosing layers by folder** (`tests/unit/`, `tests/integration/`): 1,900 tests to move, and a test's place could disagree with what it needs.
