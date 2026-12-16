# 31. Chaos campaigns: seeded random faults with quiet gaps, one campaign at a time

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

Task 5.6 evaluates the detector on the running shop over a long stretch of time:

- an alert inside a fault's window is a hit;
- an alert outside every window is a false alarm;
- a fault with no alert is a miss;
- the time from a fault's `started_at` to its first alert is its time to detect.

That needs a stretch of time in which every fault and every quiet minute is known. With single faults (ADR 0030), someone would have to type each fault, wait, and type the next one. The gaps would be uneven, and the run could not be repeated to compare two models.

Some constraints:

- One thing at a time (ADR 0030): two faults at once can't be told apart in the alerts.
- A fault's effects outlast it: a restarted service logs its start-up, and an incident needs time to close. Faults back to back would merge into one incident.
- The controller can be stopped or crash mid-campaign.
- The shop's traffic follows a day squeezed into an hour (ADR 0019), so quiet time at different moments sees different traffic.

## Decision

A **campaign** runs N faults in a row, drawn at random from a recorded seed, with a quiet gap before each fault and after the last (`campaigns.py`). It is a row in `chaos.campaigns`, and each of its faults points to it (`chaos.faults.campaign_id`, migration 0002).

- **The plan** (`make_plan`) is drawn before anything starts, and stored in the row:
  - `random.Random(seed)`. The seed is given, or drawn at random, and it is recorded either way. The same seed and settings give the same plan (a property test checks it). That is the same faults and gaps, not the same shop: traffic differs from run to run.
  - **Shuffled rounds:** each round has every scenario once, in random order, and a round never starts with the scenario that ended the one before. So each scenario comes up as often as the others, and never twice in a row.
  - **Gaps:** drawn evenly between `gap_min_s` and `gap_max_s`, to a tenth of a second.
  - **Durations:** each scenario's own, or one length for every fault.
  - **Defaults:** 6 faults (one round), gaps of 300 to 600 s, so about an hour.
- **The run:**
  1. The campaign **claims the runner** (`Runner.claim`). Until it ends, a manual fault or a second campaign gets 409 `busy`, also during the gaps: a fault in a gap would make true alerts look like false alarms.
  2. For each step, it waits for the gap, starts the fault, and waits until it has ended.
  3. It waits for one last gap, so the last fault's effects die down inside the campaign.
  4. A gap counts from the moment the previous fault was healed. Like the faults, gaps are timed by the clock that stamps the rows (`pause_until`, ADR 0030).
- **How a campaign ends:**

  | Status    | When                                                                                                    |
  | --------- | ------------------------------------------------------------------------------------------------------- |
  | `ended`   | its plan ran to the end                                                                                 |
  | `stopped` | `POST /campaigns/{id}/stop`, or the controller was stopped; a fault in place is healed first            |
  | `failed`  | a fault could not be injected or healed; no more faults start, as the shop is in a state no one planned |
  | `aborted` | the controller died; at its next start the row is marked, and the runner heals what was left (ADR 0030) |

  A campaign's fault stopped by hand (`POST /faults/{id}/stop`) ends early, and the campaign goes on with its next gap.

- **Stopping a fault that is still being injected** now waits until it is in place, then heals it (the runner's lock). Before, `stop` could answer 409 `not_running` for a fault that the database already showed as running. Testing campaigns found this.
- **API:**
  - `POST /campaigns` takes `count` (1 to 100), `gap_min_s` and `gap_max_s` (1 to 3600), `scenarios`, `duration_s` and `seed` (below 2⁵³, so JSON keeps it exact).
  - `GET /campaigns`, `GET /campaigns/{id}` (with its faults), `POST /campaigns/{id}/stop`.
- **Client:** `chaos-controller campaign|campaigns|stop-campaign`, and `task chaos:campaign`, `chaos:campaigns`, `chaos:campaign-stop`. With `--wait`, the client prints each fault as it starts and ends.
- **Metrics:** `chaos_campaigns_total{status}`, `chaos_campaign_active`.

## Consequences

- **What the evaluation (5.6) uses:**
  - The campaign's `started_at` to `ended_at` is the evaluation period.
  - Its faults' windows are the positives.
  - Failed and aborted campaigns are left out, or cut at their `ended_at`.
  - Running the same seed again gives a second campaign with the same plan, for comparing two models.
- **A default campaign takes an hour, and blocks every other fault meanwhile.** To try something by hand, stop it first (`task chaos:campaign-stop`).
- **No resume:** an aborted campaign is run again from the start, with the same seed if wanted. Resuming would leave a hole, the time the controller was down, that is neither fault nor quiet time.
- **Gaps of 1 s are allowed** (for tests and quick demos), but short gaps let one fault's incident run into the next. The defaults are the ones to evaluate with.
- **Tests** (`test_campaigns.py`, and campaign tests in `test_app.py` and `test_cli.py`; 115 in all for chaos-controller):
  - Property tests for the plan (Hypothesis).
  - Campaigns run through the runner, against a real Postgres, with recorded targets.
  - The API in real uvicorn, and the client against a fake controller.
  - Each of these deliberate breaks was caught:

    | Break                                                   | Caught by                                                           |
    | ------------------------------------------------------- | ------------------------------------------------------------------- |
    | a round may start with the scenario that ended the last | `test_a_plan_gives_every_scenario_its_turn_with_gaps_in_bounds`     |
    | gaps timed by the event loop's clock                    | `test_the_gaps_are_timed_by_the_ground_truth_clock`                 |
    | no gap after the last fault                             | `test_a_campaign_runs_its_plan_with_quiet_time_around_each_fault`   |
    | the campaign goes on after a fault failed               | `test_a_fault_that_cannot_be_healed_ends_its_campaign`              |
    | manual faults ignore the campaign's claim               | `test_while_a_campaign_runs_no_other_fault_or_campaign_starts`      |
    | `stop` does not wait for a fault being injected         | `test_a_fault_stopped_while_it_is_injected_is_healed_once_in_place` |

## Alternatives considered

- **A fresh random choice for every fault:** in a short campaign, a scenario may never come up, and the same one may run twice in a row, so two incidents merge into one.
- **A fixed order** (each scenario in turn): every fault would always follow the same neighbour. Shuffled rounds vary what comes before each one.
- **Overlapping faults,** as real outages sometimes are: then an alert can't be tied to one fault. A combined fault could later become its own named scenario.
- **Resuming a campaign after a restart:** see Consequences.
- **A scheduler outside the controller** (a script calling `POST /faults` in a loop): nothing would stop a manual fault in a gap, and nothing would link the faults into one evaluation period.
