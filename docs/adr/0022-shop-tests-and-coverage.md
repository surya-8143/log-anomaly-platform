# 22. How the shop is tested: real HTTP and a real database, coverage as a map

- **Status:** Accepted. [ADR 0080](0080-coverage-floors.md) added a floor in CI for each service; the map is still read.
- **Date:** 2026-12-16

## Context

Task 3.8 asks for tests in each shop service: Vitest and supertest in the storefront, pytest and Testcontainers Postgres in orders, Go table tests in payments. Each feature since 3.1 already came with its tests (the git workflow rule), so most of that existed. The open questions were what the tests still did not run, whether those parts mattered, and how to see this again later without guessing.

A coverage tool answers "which lines ran during the tests". It does not say whether a test checked anything. It can serve as a map (where to look) or as a target (a number CI enforces). The three services use three tools that count differently: V8 counts statements in the storefront, coverage.py counts lines and branches in orders, and Go counts statements in payments.

## Decision

**Every service is tested through its real interfaces, and coverage is a map that a person reads, not a target.**

How each service is tested:

| Service    | Requests                                                                                    | Neighbours                                                                                              | Startup and shutdown                                                               |
| ---------- | ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| storefront | Vitest + supertest against the Fastify app on a random port                                 | a fake shop-orders (a plain Node `http` server) that answers late, badly or not at all                  | `server.ts` started as its own process: bad setting, port taken, probe, SIGTERM    |
| orders     | pytest against the app running in uvicorn on a random port                                  | Postgres and Toxiproxy in Testcontainers (started once per run, reset per test); a fake payments server | `serve` with its port taken; `migrate` with and without a database                 |
| payments   | Go table tests with `httptest`; the full handler chain (faults, logging, recovery, metrics) | none: payments calls nobody                                                                             | `run()` in the test process: starts, stops on cancel, fails when its port is taken |

`task shop:cover` runs all three test suites with coverage switched on. It prints a summary per service and writes an HTML report to each service's `coverage/` folder (gitignored). It is not part of CI.

- **No percentage target.** Each line the tests do not run is read and either tested or left out on purpose with a reason (the table below). A target would reward tests that run lines without checking anything, and the three tools measure different things, so one number for the shop would mean nothing.
- **Branch coverage is on** in orders (`branch = true`); V8 and Go count branches or statements by default.
- **`server.ts` is left out of the storefront's coverage.** Its tests start it as a child process, which V8 coverage in Vitest cannot see. The tests still run it.
- **Orders' coverage is set by folder, not package name** (`--cov=services/shop-orders/src/shop_orders`). Alembic loads `migrations/env.py` under another module name, and coverage would not count it otherwise.

Reading the map found three real bugs, each now fixed and tested:

| Service    | Bug                                                                                                                                                           | Now                                                                                                                                  |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| orders     | With its port taken, it logged "orders started" (before binding), then an error with the address inside the text, then exited 3.                              | It binds first (`cli.bind`), then logs one `critical` "orders failed to start" line and exits 1.                                     |
| storefront | A bad setting (say `PORT=abc`) printed a raw stack trace and exited 1.                                                                                        | One `fatal` JSON line "invalid settings" with the detail in a field, then exit 2 (the same code as orders and payments).             |
| payments   | During a latency fault, a caller that hung up was not noticed: the payment was still authorized. Go sees a hang-up only after the request body has been read. | `withFaults` reads the body before waiting (`readBodyFirst`), and every handler checks for a gone caller before it changes anything. |

Lines left untested on purpose:

| Where                                                                                     | Why not tested                                                                                                        |
| ----------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| storefront `app.ts`, `faults.ts`, `logger.ts`: defaults for options the tests always pass | The defaults (`Math.random`, `process.exit`, a logger to stdout) are what the tests replace to stay predictable       |
| storefront `carts.ts`, `orders.ts`: guards                                                | States the code cannot reach today: a cart line whose product left the catalog, a thrown value that is no `Error`     |
| payments `healthcheck.go`, `logging.go`, middleware defaults, `main.go` shutdown errors   | Fallbacks for errors that `net/http` and `slog` do not return in practice (a bad probe URL, a request with no logger) |
| orders `__main__.py` and the success path of `serve` through `main`                       | `running_shop` in the tests binds and runs the same server; `__main__` is one line                                    |
| orders middleware: an exception after the response has started                            | Starlette cannot send a second response then; the line only logs                                                      |
| orders `migrations/env.py` offline mode                                                   | Alembic's SQL-script mode; the project never uses it                                                                  |
| storefront: SIGTERM on Windows                                                            | Windows has no signals; `process.kill` ends the child at once. The test runs in CI (Linux) and passed in the image    |

## Consequences

- After 3.8: storefront 99.1 % of statements and 93.9 % of branches, orders 98 % (lines and branches), payments 95.6 % of statements. These are a snapshot, not a promise.
- Tests now cover each service starting, failing to start and stopping, not only answering requests. Those were the parts where the bugs were.
- Nothing keeps coverage from falling. After a large change, someone has to run `task shop:cover` and read the new gaps. That is the price of having no target.
- The storefront's startup tests start real processes, about 1–2 s each; the suite takes a few seconds longer.
- Two leak loops (orders and payments) got an interval parameter so a test can run them in milliseconds instead of seconds.

## Alternatives considered

- **A coverage gate in CI (say 90 %):** it would push tests toward the easy lines, and one threshold over three tools that count differently is not one measure.
- **Codecov or Coveralls:** free for public repos, but they add an account, a token in CI and an outside service, for a report that `task shop:cover` already writes locally.
- **Starting the storefront in the test process** (moving `server.ts` into a function): coverage would see it, but the test would have to fake `process.exit` and signals, which are exactly what it checks.
- **Collecting the child process's coverage** (`NODE_V8_COVERAGE`, then merging reports): it works, but it adds a merge step for about 40 lines that the tests already run.
- **Mocks instead of real neighbours** (an in-memory database, a mocked HTTP client): faster, but they would miss what the bugs above were about: ports, sockets, hang-ups and real SQL through Toxiproxy.
