# 54. The Chaos Lab's faults: started through chaos-controller, with the demo's limit

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.3 (e) asks for chaos: list the scenarios and run them. On 2026-12-22 the user chose who may start one:

- any signed-in user may list the scenarios and the faults;
- the admin may start any fault at any time;
- demo viewers may start one too, at most one run every 10 minutes for all of them together.

The dashboard's Chaos Lab page uses this (task 7.2). A recruiter trying the demo presses a button, the shop breaks, and the detector should notice.

chaos-controller (ADR 0030) already does the work:

- **Its API** on :8120 (Compose profile `chaos`) takes `Authorization: Bearer <FAULT_TOKEN>`. It has `GET /scenarios`, `POST /faults {scenario, duration_s?}` and `POST /faults/{id}/stop`.
- **Its six scenarios** each have their own length: `db_outage` and `payments_crash` 60 s; `db_latency`, `error_spike`, `memory_leak` and `slow_payments` 120 s. A start may ask for 1 s to 1 hour.
- **It runs one fault at a time.** A second start, or a start during a campaign (ADR 0031), is refused with 409 `busy`. One at a time keeps each fault's ground truth clean.
- **It records every fault in `chaos.faults`**, from `started_at` (in place) to `ended_at` (healed). That is the ground truth the evaluation reads (ADR 0043).
- **Its errors** are `{"error", "message"}`: 400 for an unknown scenario or a bad body, 404, 409, and 502 when a target failed.

## Decision

**Through chaos-controller, never around it.** The API starts and stops faults only by calling the controller's API. It does not call the shop's fault hooks, and it does not write `chaos.faults`. One fault at a time, and its ground truth, stay where they are enforced.

**The routes** (`chaos.py`):

- **`GET /chaos/scenarios`**, for anyone signed in: the controller's scenarios, with `next_start_at` (when this user may start one; null means now) and `demo_every_s` (600).
- **`GET /chaos/faults`**, for anyone signed in: read from `chaos.faults` itself, as every other read is (ADR 0051).
  - It gives the newest first, in keyset pages on `id`, filtered by `scenario` and `status`.
  - Each fault has `started_by`: the role of whoever started it through the API. Null means it came from a campaign or the controller's own API.
  - The list works with the controller stopped.
- **`POST /chaos/faults`** `{scenario, duration_s?}`, status 201:
  - **An admin** starts any scenario, for any length up to an hour.
  - **A viewer** starts a scenario at its own length. If a length is asked for, the answer is 403 "viewers start a scenario at its own length".
  - **Viewers together** start at most once in 10 minutes. Otherwise the answer is 429 "the demo starts one fault every 10 minutes: try again in N s", with `Retry-After: N`.
  - The admin's starts do not use up the viewers' turn.
- **`POST /chaos/faults/{id}/stop`**: heal it now. Admins only (403 for a viewer).

**The limit is counted in `api.chaos_starts`** (migration 0004). It holds one row per start through the API: user, role, scenario, the length asked for, when, and the controller's fault id.

- The limit is the viewers' newest row plus 10 minutes.
- A viewer's start runs in one transaction, under `pg_advisory_xact_lock`. The transaction checks the limit, calls the controller, and records the start. Two demo clicks at the same moment wait for each other, so the second sees the first and gets 429.
- A start the controller refuses records nothing. It costs the demo nothing.
- The same rows give `started_by`.

**The controller's answers are passed on** (`controller.py`), with its own message as the `detail`:

| The controller                      | The API                                                                                |
| ----------------------------------- | -------------------------------------------------------------------------------------- |
| 400 unknown scenario                | 422                                                                                    |
| 404, 409 (busy or not running), 502 | the same                                                                               |
| 401 (it refused the token)          | 503 "chaos controller refused the API's token": the platform's mistake, not the user's |
| no answer, or no token set          | 503 "chaos controller not reachable", "chaos is not set up here"                       |
| something not a fault               | 502                                                                                    |

For a 503, the log line "chaos controller unavailable" says why. The answer does not: it shows no hosts or errors.

**A fault's times are to the millisecond**, as the controller writes them in its JSON. `chaos.faults` keeps microseconds. Cutting them in the same way keeps a fault identical in the answer that started it and in the list. The contract test found the difference.

**Settings:**

- `CHAOS_URL`: default `http://127.0.0.1:8120`, the port Compose publishes on this machine, for `task api:serve`; Compose uses `http://chaos-controller:8120`.
- `FAULT_TOKEN`: from `.env`, the controller's own token.
- `CHAOS_TIMEOUT_S`: default 30 s. A start waits until the fault is in place, for example a container killed through Docker.

Compose gives `platform-api` no `depends_on` on the controller. Without it, `/chaos` answers 503 and every other route keeps working.

## Consequences

- The Chaos Lab shows each fault's ground truth beside who started it. The page can then show what the detector found in that window.
- A viewer's start keeps one pooled connection in a transaction while the controller works, at most `CHAOS_TIMEOUT_S`. Starts are rare, and an admin's start takes no lock.
- The 10 minutes hold across API restarts and processes, because they are counted in the database, not in memory.
- The API holds `FAULT_TOKEN`, the token the shop's fault hooks and the controller take. Whoever takes over the API can break the shop. That costs the same as taking over the admin account, which can do so anyway.
- Campaigns (ADR 0031) are not exposed. They are long evaluation runs, started from the CLI. While one runs, a start through the API is a 409.
- **Tests:**
  - `api_testing.FakeController` answers in the controller's JSON shape. The route tests move the API's clock to check the limit: at minute 4 the answer is 429 with Retry-After 360, at minute 9 Retry-After 60, and at minute 10 the start succeeds. They also send two clicks at once.
  - `test_chaos_contract.py` points the API at the real chaos-controller app instead. It is served by uvicorn, with recorded targets, on the tests' Postgres. Scenarios, start, busy, stop, not running, unknown scenario, a failing target and a wrong token all go through both services' real code.
  - Not yet checked against the running stack on the laptop.

## Alternatives considered

- **Call the shop's fault hooks from the API.** That gives no one-at-a-time and no ground truth in `chaos.faults`, and duplicates the controller.
- **List the faults through the controller's `GET /faults`.** It gives the newest 100, with no pages or filters. It would know nothing of `started_by`, and would be down whenever the controller is.
- **Count the limit in the API's memory.** It would be lost at every restart and wrong with two processes. It would also leave no record of who started what.
- **Limit by running faults, not by starts.** The controller already allows only one at a time. The 10-minute gap also keeps the shop healthy most of the time, and keeps quiet windows between faults for the detector.
- **One limit per viewer account.** Every demo visitor is the one `demo` account, so today it would be the same limit. But each viewer account the admin adds later could break the shop as often again. Only a shared limit bounds how often the shop breaks.
- **A token of the API's own for the controller.** It would be safer, but the controller takes one token. Worth doing if the API were ever exposed beyond this machine.
