# 82. The end-to-end tests share one outage, in a workflow of their own

- **Status:** Accepted. Changes [ADR 0045](0045-end-to-end-test.md) and [ADR 0073](0073-playwright-end-to-end.md), whose two tests each caused an outage, and ADR 0045's rule for when the outage counts as caught.
- **Date:** 2026-12-24

## Context

Task 9.2 asks for `integration.yml`: start the Compose stack, run the integration and Playwright tests, and upload traces when a test fails. Phase 9 wants a full run in about 15 minutes. The end-to-end job alone took 16 to 23, and almost everything else in CI is done in 10.

Where the 17 minutes of one CI run went:

| Part                                                                            |        Time |
| ------------------------------------------------------------------------------- | ----------: |
| Set up the job, build and start the stack, and the first test's outage          | about 3 min |
| Wait for the incident of the stack's own start to resolve                       |  4 min 25 s |
| Wait for the first test's incident to resolve, before the second test may start |   4 min 5 s |
| The browser's test: an outage, its detection, its incident resolved             |  5 min 18 s |

Both tests caused the same fault, a database outage of 60 seconds. One started it from the command line and looked in platform-db; the other started it in the dashboard and looked at the page. An incident must resolve before the next fault, or the next one's anomalies would join it. So the second outage cost its own time and the first one's wait.

## Decision

**One outage, looked at from both sides.** The browser starts it and follows it, as before. Two tests then share what it left:

- `test_the_dashboard_follows_a_chaos_run`: the page showed it. It was started by the admin through the API, detected within 120 s, major or critical, and resolved.
- `test_an_incident_holds_its_outage`: platform-db holds it. An incident took shop-orders' error lines from the time of the fault, is major or critical, and nobody was notified.

The browser's failure does not stop the second test, which then answers the first question anyone would ask: is it the dashboard, or the platform behind it?

**An incident already open counts.** ADR 0045's test failed when the fault's anomalies joined an incident opened before it. That happened in the first CI run of this change: the wait for quiet ended with no incident open, 40 s before the fault a weak alarm about the minute before opened one, and the fault's anomalies joined it. It rose to critical, and the dashboard rightly said "Detected", 19.6 s after the injection. Only the test called it a failure. No wait can rule this out, since an alarm can always come between the last look and Start. The test now follows [ADR 0043](0043-chaos-evaluation.md), as the dashboard does: a fault is detected whichever incident took its signs.

So that an unrelated alarm cannot pass for the outage, the test asks for what the outage itself causes: a minute of shop-orders with error lines, judged anomalous, within the fault's span. In the everyday stack's history:

- all 7 database outages that the detector could judge left one, 32 to 94 s after the injection. 2 of the 7 had joined an incident already open;
- outside every fault there were 2, in 901 judged minutes of shop-orders. The one whose lines are still kept was a real error, a database call that failed after 2.2 s.

The wait for quiet stays. The stack's own start looks like a crash of three services (ADR 0045), and by then it is over.

**A workflow of its own,** `integration.yml`, that `ci.yml` calls as its job `e2e`. It still follows `affected`, and the last job `ci` still waits for it ([ADR 0081](0081-ci-runs-what-a-change-can-affect.md)); as an independent workflow it could do neither. It can also be started by hand on any branch.

**Python's integration tests stay in the `test` job.** The plan had them here. They start single containers, not the stack, and since ADR 0080 a component's coverage is counted over all its layers at once. Moved, each half would be below its floor, or their data would have to be carried between jobs and joined.

**A failure keeps the browser's trace,** a screenshot and Playwright's report as the artifact `playwright`, for 7 days. This was already so, and had never been seen to work. The first CI run of this change failed on purpose, and left one of 17 MB.

## Consequences

- **The end-to-end job takes about 12 minutes in CI,** and `task test:e2e` 11.5 instead of 20.5 on the laptop beside the everyday stack.
- **No test starts a fault from the command line in the whole stack any more.** The command's own tests run it against a stand-in for the controller, and the controller's against a real Postgres. `task chaos` uses the command by hand.
- `task test:e2e:ui` is gone: it ran the browser's test alone, which is now the whole of `task test:e2e`.
- The tests no longer require the fault to open an incident of its own. The output says whether it opened one or joined one.
- **The time still varies,** with how long incidents stay open: the storefront's alerts in quiet minutes hold some open longer (ADR 0043). The job's limit is 45 minutes, for the slowest run the tests themselves allow.

## Alternatives considered

- **Two jobs at the same time, each with its own stack:** as quick and nothing given up, for twice the machine time. The laptop's run would have stayed at 20 minutes.
- **An incident that resolves after 1 quiet minute instead of 3, in the test alone:** the test would no longer run what the platform runs, and one fault could end up as two incidents.
- **Do not wait for the start's own incident:** the outage would join it, and the test could not tell the fault's detection from the start's.
- **A stricter wait, or a new outage when an alarm comes just before the first:** the first only makes it rarer, and the second costs another 5 minutes to repeat something the platform did right.
- **Prebuilt images:** building them takes about a minute of the run. Task 9.5 publishes images; a pull request still has to build its own.
