# e2e: the platform in a browser

A Playwright test that uses the dashboard as a reader would (task 8.1, [ADR 0073](../docs/adr/0073-playwright-end-to-end.md)):

1. sign in as the admin, by the form;
2. start a database outage in the Chaos Lab;
3. see it detected within 120 s;
4. open its incident, with the fault as its ground truth;
5. see the incident resolved within 15 minutes, after the fault healed.

The test runs against a stack of its own, not the everyday one: [deploy/tests/test_e2e.py](../deploy/tests/test_e2e.py) starts the Compose project `log-anomaly-e2e` (ADR 0045), waits until no incident is open, and runs this spec. Then it checks that the API recorded the admin's start, and that an incident in platform-db holds the outage's error lines ([ADR 0082](../docs/adr/0082-one-outage-for-the-end-to-end-tests.md)).

## Run it

```sh
npm ci                # once: the JS packages, Playwright among them (no browser download)
task test:e2e         # about 12 minutes; needs Docker
```

It can run next to the everyday stack: it publishes nothing on a fixed port.

Playwright drives a browser that is already installed: Microsoft Edge on Windows, Google Chrome on Linux (CI). If you install the packages yourself, set `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1` so it downloads no browser of its own.

## What it needs, and where it comes from

The spec reads three settings. The pytest test sets them; nothing in `.env` does.

| Setting              | From                                                                                     |
| -------------------- | ---------------------------------------------------------------------------------------- |
| `DASHBOARD_URL`      | `docker compose port dashboard 8080`: the port Docker picked                             |
| `E2E_ADMIN_USERNAME` | `admin`, the account api-migrate creates                                                 |
| `E2E_ADMIN_PASSWORD` | a password the test makes for each run (`secrets.token_urlsafe`) and gives the stack too |

The stack's JWT secret is also new for each run, so the password and the session are worthless once the stack is removed.

## What to look at

- **Its output.** pytest prints Playwright's (`-rP`), with two timings: `detected: N s after Start` and `resolved: N s after the fault healed`.
- **When it fails.** Playwright keeps a trace and a screenshot in `e2e/test-results/`, and its HTML report in `e2e/playwright-report/` (both gitignored). Open the trace with `npx playwright show-trace e2e/test-results/<test>/trace.zip`. It shows each step, the page at that moment, and the network. In CI, the e2e job uploads both folders as the artifact `playwright` when it fails.
- **The stack's side.** pytest's failure message ends with the stack's containers, platform-db's counts and the last lines of the services that judge.

## Files

- [playwright.config.ts](playwright.config.ts): one worker, no retries, a 20-minute limit, the browser's channel, locale and time zone.
- [tests/chaos-run.spec.ts](tests/chaos-run.spec.ts): the steps and their budgets.
- [tsconfig.json](tsconfig.json): checked by `npm run typecheck --workspace e2e` (and `task lint`).
