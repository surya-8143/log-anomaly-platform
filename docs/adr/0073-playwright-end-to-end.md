# 73. The end to end in a browser: Playwright, an installed browser, the Compose test's stack

- **Status:** Accepted. [ADR 0082](0082-one-outage-for-the-end-to-end-tests.md): both end-to-end tests now share one outage, which the browser starts.
- **Date:** 2026-12-23

## Context

Task 8.1: "Playwright end-to-end test (`e2e/`): log in → run a chaos scenario → the incident appears within budget → it resolves after the fault ends."

What was tested before:

- **The Compose test** (task 5.7, ADR 0045) runs the whole stack as its own project. It injects a database outage from inside chaos-controller's container and reads platform-db for the incident it must open. It never touches the API, nginx or the page.
- **The component tests** (ADR 0071) render each page against a fake API (MSW). The real API, nginx and the detector are not there.

No test covered the chain a reader uses: the sign-in form, the refresh cookie, nginx's proxy, the API's chaos routes, the controller, the detector, the correlator, and the Chaos Lab and incident pages showing what happened.

The constraints:

- $0, and each download approved first. Playwright is 3 npm packages, about 19 MB. Its own browsers are a few hundred MB more for each platform, and they install into `%LOCALAPPDATA%` on C:, which is almost full.
- The user's `.env` holds their admin password, JWT secret and Discord webhook. A test must not read them or use them.
- It must run on the Windows laptop and in CI's Ubuntu runner.
- RAM: Docker has 8 GB, and the laptop's everyday stack may be running too.

## Decision

**A Playwright spec, `e2e/tests/chaos-run.spec.ts`, in its own npm workspace `e2e/`. pytest runs it, against the Compose test's own stack, after that stack is quiet. The admin signs in by the form, with a password made for that run.**

**The workspace.**

- `e2e/` depends on `@playwright/test` 1.66.1 only.
- Its script is named `e2e`, not `test`, so `task test` (`npm test --workspaces`) leaves it out.
- `task lint` checks it like the rest: ESLint, its own `tsc`, Prettier.

**The browser.** Playwright drives a browser that is already installed (`channel`):

- Microsoft Edge on Windows (`msedge`). Windows ships it.
- Google Chrome on Linux (`chrome`). GitHub's Ubuntu runner has it.
- `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1` on install, here and in CI, so nothing else is downloaded.
- The page runs headless, in en-US and Asia/Kolkata, at 1280×900, as the component tests pin it (ADR 0071).

**The stack.** The Compose test's project, `log-anomaly-e2e` (ADR 0045), gets the `api` profile: platform-api, api-migrate and the dashboard.

- `deploy/e2e/compose.yml` publishes the dashboard on a port Docker picks (`127.0.0.1::8080`). It publishes platform-api on none: the browser reaches the API through nginx, as a reader does.
- The test reads the port with `docker compose port dashboard 8080`.

**pytest runs Playwright.** `deploy/tests/test_e2e.py` has a second test, `test_the_dashboard_follows_a_chaos_run`, in the same module-scoped stack as the first:

1. It waits until no incident is open: the stack's start, or the first test's fault, has opened what it opens, and that incident has resolved. Otherwise the page's fault would join an incident that was already open.
2. It runs `node node_modules/@playwright/test/cli.js test` in `e2e/`. The environment gets:
   - `DASHBOARD_URL`;
   - `E2E_ADMIN_USERNAME` and `E2E_ADMIN_PASSWORD`;
   - none of `.env`'s settings.
3. If Playwright fails, pytest fails with the end of its output and the stack's diagnosis. The diagnosis is the containers, platform-db's counts and the judging services' last lines.
4. It checks platform-db: the API recorded one start after the last fault (`api.chaos_starts`), by the admin, of `db_outage`.

pytest drives the run, not Playwright's own setup, so that one place starts and removes the stack. ADR 0045's isolation check runs before anything starts. A failure says what the stack was doing.

**The sign-in.**

- `environment()` makes two values for each run, with `secrets.token_urlsafe`:
  - an admin password (32 characters);
  - a JWT secret (64 characters).
- They go to api-migrate and platform-api through the environment, and to Playwright. The test never writes them down or shows them.
- The isolation check fails if platform-api's JWT secret, or api-migrate's admin account, is not the test's own. It shows no value.

**The steps, and their budgets.**

1. **Sign in.** Fill Username and Password, press "Sign in as admin", and see Overview with the admin's name.
2. **Start.** Open the Chaos Lab. Wait up to 60 s for "Start Database outage" to be enabled; it is disabled while another fault is in place. Press it, and see `?fault=N` in the URL.
3. **Detected.** In the region "Fault N: Database outage", the verdict says Starting or Watching, then Detected within **120 s** of the press.
   - ADR 0043's target is a median time to detect of 60 s.
   - A database outage opened its incident 23 to 48 s after the injection in campaign 4, and 41 s in Phase 7's live run.
   - The rest is room for the injection, a slower machine and the page's read every 4 s.
4. **The incident.** Open the incident's link from that region. Its page shows "Fault N: db_outage" as its ground truth, and its severity is major or critical: shop-orders' own lines are errors (ADR 0041).
5. **Resolved.** The page says "resolved" within **15 minutes**, and its Resolved time is later than the fault's Healed time.
   - An incident resolves once the detector has judged 3 minutes past its latest anomaly (ADR 0041).
   - Database outages that no other fault followed soon resolved 210 to 636 s after they healed: three of campaign 4's (219-257 s), two started by hand (211 s, and 636 s at 02:51 IST), Phase 7's live run (210 s) and this test's first run on the laptop (412 s). The long ones stayed open on the storefront's alerts in quiet minutes, which have no error lines (ADR 0043).
   - Campaign 4's fault 23 resolved 658 s after it healed, but only because the campaign's next fault started 302 s later and joined its incident. The test starts one fault.
   - The budget starts at "Detected", about 30 s before the fault heals, so 15 minutes leaves about 5 minutes over the longest seen. 10 minutes, the first choice, would have failed the 636 s one.
   - The page reads an open incident every 30 s.

The two times are printed (pytest `-rP`) and kept as annotations in Playwright's HTML report.

**How the spec finds things.** By role and name, as the component tests do (ADR 0071):

- the region by its heading;
- the verdict as a `status` with a verdict's words;
- the incident's link by its 8 hex characters;
- a fact by its term.

It uses no CSS classes and no test IDs.

**The results.**

- Playwright's list reporter prints to pytest's output.
- Its HTML report goes to `e2e/playwright-report/`.
- On a failure it keeps a trace and a screenshot in `e2e/test-results/`.
- Both folders are gitignored. CI uploads them when the job fails, for 7 days.

**The tasks.**

- `task test:e2e` runs both tests (about 20 minutes).
- `task test:e2e:ui` runs the browser's alone (`-k dashboard`, about 15 minutes).
- CI's e2e job runs both. It now sets up Node and runs `npm ci`, and its limit is 75 minutes.

## Consequences

- Every pull request tests the chain from the sign-in form to the detector and back to the page.
- Words and roles are now a contract. A new verdict word, a renamed button, or a heading taken from a region breaks the spec. That is on purpose: a reader would lose their way too. Change the page and the spec together.
- CI's e2e job takes longer: the browser test waits for the first test's incident to resolve, then runs its own fault until its incident resolves.
- A trace can hold the password typed into the form, and the session's cookies. Both are worthless once the stack is removed: the password and the JWT secret are new for each run. So CI's uploaded traces give nothing away.
- The browser's version is not pinned: Edge and Chrome update themselves. A browser update that breaks Playwright would fail this test, and the fix is a newer Playwright.
- The laptop needs Edge (Windows has it) and `npm ci`. Without Playwright installed, the test fails and says to run `npm ci`.
- The test's stack adds platform-api (about 80 MB) and the dashboard (about 4 MB) to the Compose test's memory.

## Alternatives considered

- **Playwright's own browsers (`npx playwright install chromium`):** a few hundred MB on C: on the laptop, and a download in every CI run. An installed browser is enough for one spec. Cross-browser runs are not what this test is for.
- **Cypress:** a larger download (its own app), and the plan names Playwright.
- **Playwright starting the stack itself (`globalSetup` with `docker compose`):** it would repeat ADR 0045's isolation, settings removal and diagnosis in TypeScript. That is two ways to start one stack.
- **Signing in with "Try the demo":** it needs no password, but it does not test the form or the password check. The demo also starts at most one fault every 10 minutes (ADR 0054), and the user chose the admin.
- **A fixed test password in `e2e.env`:** it would be committed, gitleaks would flag it, and anyone reading the repo would know it. The run-time one is never written down.
- **Its own Compose stack for the browser test:** another 8 minutes to start. The module-scoped stack serves both tests.
- **Starting the fault through the API from the test (Playwright's `request`):** it would not test the Chaos Lab's button, which is the step the plan names.
