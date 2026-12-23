# 68. The Chaos Lab: a fault's detection, judged by the API

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Task 7.2's last part is the **Chaos Lab:** "run a scenario and watch detection live with a time-to-detect timer". Phase 7 is done when "a full chaos run can be watched end to end in the UI".

What the API already gives (ADR 0054):

- **`GET /api/chaos/scenarios`:** chaos-controller's six scenarios, and `next_start_at`, when this user may start one. 503 when the controller cannot be reached.
- **`GET /api/chaos/faults`:** every fault, the newest first, with its ground truth (`started_at`, `ended_at`) and who started it.
- **`POST /api/chaos/faults`:** start one. A viewer (the demo) starts a scenario at its own length, all viewers together once in 10 minutes (429). 409 while another fault is in place.
- **`POST /api/chaos/faults/{id}/stop`:** heal it now, for admins.
- **The live feed** (ADR 0056): `anomaly`, `judged` (how far the detector has scored) and `incident` frames.

What the page needs and nothing gives: **whether the platform noticed this fault, and when.** ADR 0043's rule decides it. An anomaly is a sign of a fault when its lines' time meets the fault's span: from the injection to 120 s after the healing, a window's end excluded and a trace's last line included. The time to detect runs from the injection to the first sign an incident took. That rule lives in SQL in `ground_truth.py` (ADR 0067) and in Python in `logad chaos-eval`. A third copy in TypeScript would be a third place to keep in step.

What the data holds, read on 2026-12-23:

- **39 faults.** Faults 1 to 13 ran on 2026-12-16, in the chaos-controller's tests (Phase 4). The detector scored its first minute on 12-21 at 06:45 UTC. Faults 14 to 39 are campaign 4 and its neighbours, on 12-21.
- **32 incidents.**

## Decision

**One new route, `GET /api/chaos/faults/{fault_id}`** (`detection.py`), for anyone signed in. It returns the fault, as the list has it, with:

- **`until`:** where its span ends; null while it is in place.
- **`incidents`:** the incidents that took a sign of it. Each comes with its status, its severity, how many of its anomalies are signs, and when the first was found and taken. The first to take one comes first.
- **`first_detected_at`, `first_joined_at` and `time_to_detect_s`:** from the injection to the first sign an incident took, as chaos-eval measures it. A sign the detector found that no incident took is not a detection. What the platform tells its people is the incident.
- **`judged_until`:** how far, in the lines' time, the detector has scored.
- **`judged_minutes`:** the minutes it scored that meet the fault's span, every service's.
- **`verdict`:**
  - `starting` (not injected yet), `failed` (never injected: failed or aborted);
  - `detected`: an incident took a sign of it;
  - `missed`: none did, the detector scored minutes of its span, and it has judged a whole minute past the span. By then a sign of the span's last minute would have been found and taken;
  - `unjudged`: the same, but the detector scored none of the span's minutes. It was not running, so whether the platform would have noticed is not known. Faults 1 to 13 are these;
  - `watching`: none of these yet.
- **`checked_at`:** the API's clock, for the page's stopwatch.

`ground_truth.py` gains `anomaly_meets_fault()`, which the incident's faults (ADR 0066) now use too. `detection.py` is a module apart from `chaos.py` because `incidents.py` imports `chaos.py`, and this route reads the incidents' tables.

**The page (`/chaos`):**

- **Start a fault:** a card for each scenario, with its name for people ("Database outage"), its own words, its target and its length, and a Start button. The buttons wait while a fault is in place ("Fault 12 is in place: chaos-controller runs one fault at a time"). They also wait while the demo's 10 minutes run, with a countdown, and the page asks again when it ends. A start the API refuses says why, in its words. When the controller cannot be reached, the page says so, and the rest still shows.
- **The watched fault is in the address** (`/chaos?fault=12`). Starting one goes there, a fault in place is offered ("Watch it"), and the recent faults (the newest 10) link to theirs.
- **Watching one:**
  - a **stopwatch**: it runs from the injection by the API's clock, the page's clock set against `checked_at`, and stops at the official time to detect. It says "not detected", "not judged" or "never injected" when it will not stop;
  - the **verdict**, with what it means for this fault;
  - the **facts**: asked for, injected, healed (or due), where its span ends, status, who started it, and the minutes scored in its span;
  - a **timeline** (the incident page's chart, ADR 0066). It shows the fault and its 2 minutes after; a line for how far the detector has judged, drawn only once it has scored a minute of the span; each service's unusual minutes and requests; and a diamond where each incident took its first sign. It runs from a minute before the injection to 3 minutes after the span ends, or with no end while the fault is in place. It has its table;
  - the **incidents that took a sign**, each linking to its page;
  - for an admin while it is in place, **"Heal it now"**.
- **While it is watched,** the fault is read again every 4 seconds while it starts, is in place, or is still `watching`. It is also read at once when the live feed sends a `judged` or an `incident` frame. The feed's anomalies are drawn as they come, merged with the API's list (the newest 200 in the stretch) by ID. After a gap in the feed (`missed`, or a new connection) both are read again.
- **The page decides nothing about the fault:** which anomalies are signs, the time to detect and the verdict are the API's. It draws every anomaly in the stretch.

**Charts:** a time axis whose ticks are under a minute apart now asks for one tick in 88 px, not 64, because "23:15:00" is wider than "23:15". A tick label the chart's right edge would cut is left out. Both timelines get these.

`LiveState`, the live feed's state in a header, moves from Live Logs to `components/live-state.tsx`, and the Chaos Lab shows it too. `faultItems` and `startedBy` (incident page) take the fields they read, so the Chaos Lab's fault uses them. The placeholder page is gone.

**Checked by eye:** headless Edge over its DevTools protocol at 1280 and 760 px, light and dark, on the faults above. It ran with platform-db, the API and Vite, then chaos-controller alone for the cards. The full live run was not possible: 1.8 GB of the 16 GB was free, and the shop, the pipeline, the detector and the correlator need several more. No fault was started.

- **What it shows:**
  - **25 of the 26 judged faults were detected.** The time to detect ran from 21.3 s (payments_crash) to 138.2 s (memory_leak), with a median of 34.9 s;
  - **one fault was missed:** fault 17, error_spike. The detector scored 15 minutes of its span and found one unusual storefront minute after it;
  - **13 faults are not judged.**
- **Found and fixed:**
  - the first verdict rule called faults 1 to 13 missed, though the detector never looked at them: hence `judged_minutes` and `unjudged`;
  - the timeline of a past fault ran to the newest anomaly, four hours on, and the fault was a sliver;
  - the detector's line ran to the day's last scored minute, and was drawn over a fault it never judged;
  - the last tick label was cut at 1280 px, and crowded at 760;
  - "judged the lines up to 04:42:00" on a fault of the day before;
  - "None yet." under a settled verdict;
  - "22.6 s" broke over two lines.

## Consequences

- **The demo can be watched:** a recruiter starts a fault and sees the stopwatch run until an incident takes its first sign, with the same rule and numbers as chaos-eval.
- **The rule stays in two places,** SQL and chaos-eval's Python, not three. The page has no copy to keep in step.
- **The verdict is the API's,** so a page left open on a fault settles when the API does. `missed` waits a minute past the span, for the last minute's sign to be found and taken, and can still turn into `detected` if an incident takes a sign later.
- **Polling a fault costs one request in 4 seconds** for each open page while it is watched. That is well inside the API's 300 a minute.
- **Sixty planted bugs were caught:**
  - **19 in the API:**
    - the minute past the span left out, or "at least" made "more than";
    - a fault starting called failed;
    - the time to detect from the first sign found;
    - the incidents in their IDs' order;
    - the latest sign found taken for the first;
    - every fault's signs counted;
    - faults not started through the API left out;
    - the detector's progress by the minutes' starts;
    - the time to detect rounded to the second;
    - one incident named;
    - the wrong time answered as `checked_at`;
    - detection never seen;
    - the last sign taken for the first;
    - the span's end at the healing;
    - every anomaly read as a window;
    - and in the minutes scored: every fault's counted, the trace rule for minutes, and no `unjudged`.
  - **41 in the dashboard,** among them:
    - a starting fault not in place;
    - the demo's wait over a second early, or written short;
    - IDs with a leading zero or 16 figures;
    - polling stopped while a detected fault is still in place;
    - the clock offset backwards;
    - a miss counted as running;
    - the stopwatch below zero or the offset subtracted;
    - the earlier of two progress reports;
    - the last incident named first;
    - a healed fault called in place;
    - the oldest live anomalies kept, or the same one twice;
    - the stretch's start excluded;
    - ties not broken by ID;
    - the API's copy winning over the live one;
    - a zero-length detector line;
    - services out of colour order;
    - the incident's diamond at the sign's finding;
    - a request drawn as a span;
    - the code name not capitalised;
    - the scenarios missing;
    - a live anomaly's end or a listed one's finding misread;
    - and after the fixes above: the stretch without its 3 minutes after, or starting after the injection; its end excluded, or no end; the detector's line over a fault it never judged, or not cut; "judged past" at its end; `unjudged` run as a stopwatch, or a miss called not judged; a label's whole width, or its last pixel, taken for half; as many ticks to the second as to the minute; ticks a minute apart written to the second.
- **Not seen yet:** a fault watched from its start, the stopwatch running, a 409, a 429 and the countdown, and "Heal it now". These need the full stack and the admin's sign-in. Task 8.1's end-to-end test (start a scenario, the incident within budget) will run it.
- **The recent faults' table scrolls sideways at 760 px.** Task 7.3 (responsive) looks at every page's tables.
- **An admin cannot choose a length** on the page. The API takes one; the demo cannot.
- Nothing was downloaded. The first download is 404 KB (127.6 KB gzipped), as before. The Chaos Lab's code (16 KB, 5.6 KB gzipped) comes when it first opens.

## Alternatives considered

- **The rule in TypeScript, from the anomalies and incidents the page reads:** a third copy of ADR 0043's rule, and the page would need every incident's anomalies.
- **The verdict from chaos-eval's report:** chaos-eval runs over a finished campaign from a terminal, not over one fault while it happens.
- **`missed` as soon as the span ends:** the span's last minute is scored after it ends, and its sign is taken after that, so every fault would read missed for a minute or two first.
- **`missed` by the detector's progress alone:** it calls a fault missed that the detector never saw. Faults 1 to 13 were.
- **Only the live feed, no polling:** a fault's own changes (injected, healed) are not on the feed, and a page that falls behind would never settle.
- **The time to detect counted in the browser:** two clocks, the browser's and the services', would give two answers. The page shows the API's, and its own clock only runs the stopwatch until then.
- **A timeline through the hours after a past fault:** its signs were a sliver among the campaign's. Three minutes past the span shows what came after without the rest of the day.
