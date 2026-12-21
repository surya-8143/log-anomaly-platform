# 43. Evaluating detection with a chaos campaign: faults matched to incidents in the lines' own time

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

Task 5.6 asks how well the whole platform catches real faults: incident recall and precision, false alarms per hour of normal traffic, and the median and p90 time-to-detect (target: median ≤ 60 s), per scenario. The plan's campaign is about 20 faults over about 4 hours.

Three records in platform-db hold the answer:

- **chaos-controller's faults** (`chaos.faults`, ADR 0030): each fault's scenario, when it was injected (`started_at`) and healed (`ended_at`). These are the ground truth.
- **The correlator's incidents** (`incidents.*`, ADR 0041), and every anomaly each incident took in (`incident_anomalies`). Each anomaly has its lines' time (a minute, or a request's first to last line) and the correlator's clock when it was taken (`joined_at`).
- **The detector's scored minutes** (`detector.window_scores`, ADR 0036): every minute it judged, normal or not.

Lining them up is less simple than "did an incident open during the fault":

- **One incident is open at a time** (ADR 0041). If a false alarm, or the last fault's recovery, left an incident open when a fault starts, the fault's anomalies join that incident and no new one opens.
- **Symptoms outlast the fault.** A crashed service takes time to start again, a backlog takes time to drain, and the minute in which the fault ended closes later still.
- **There are two kinds of time.** The detector judges in the lines' own time (ADR 0035): the shop's containers stamp each line. Detection itself happens in wall-clock time, and the wall clocks are chaos-controller's and the correlator's.
- **"Hours of normal traffic" must be hours the detector was watching.** A stack that stopped, or a laptop that slept, raises no alarm, and those hours must not count in the false-alarm rate.
- **The sample is small.** With about 20 faults, one missed fault moves recall by 5 points.

## Decision

`logad chaos-eval` (`task chaos:eval`, in `ml/src/logad/chaos_eval.py`) reads one ended campaign from platform-db and writes `docs/results/chaos-eval.md`, plus `ml/reports/chaos/campaign-<id>.json` with every fault, incident and number. The page is generated and never edited by hand. The definitions:

- **A fault's span** runs from its injection to 120 s after it was healed (`--margin`). The same margin labels the exported data (ADR 0032). If the controller died while a fault ran (`ended_at` is null), the span runs to the campaign's end. A fault that was never injected (`started_at` is null) is listed and not counted.
- **A signal** of a fault is an anomaly that an incident took and whose lines' time meets the fault's span. A window's end is excluded, so the minute that ends as the fault starts is not a signal; a trace's last line is included. Matching uses the lines' time, so it does not depend on how far behind the detector was.
- **A fault is detected** when an incident took a signal of it, whichever incident that was: a new one, or one already open.
- **Its time-to-detect** runs from its injection (chaos-controller's clock) to the moment the first signal was taken into an incident (the correlator's `joined_at`). This is end to end: the moment the platform knows. The page splits it in two:
  - the wait for the signal's lines to end: the minute closing, or the request finishing;
  - the delay from there to the incident: the detector's 15 s watermark, judging, Kafka.
- **An incident is matched** when one of its anomalies is a signal of some fault. The incidents counted are those whose lines start within the campaign. **Precision** is matched incidents over those. A counted incident that matches no fault is a **false alarm**.
- **Normal traffic** is the minutes the detector scored that meet no fault's span. False alarms per hour = false alarms ÷ (those minutes ÷ 60). A minute it did not score counts as neither normal nor fault. The page shows how much of the campaign was scored.
- **Alerts in normal minutes** are counted as well, whichever incident took them: per service, the window alerts in normal minutes, and the trace alerts that meet no fault's span. An alert that joins an incident still open after a fault, or that opens one which a fault's symptoms join later, makes no false alarm. With a fault every 5–10 minutes, most alerts in normal traffic end up like that, so the incident count alone understates the noise. This count was added after campaign 4's first report: it showed 1 false alarm, while the storefront's window model had alerted in 17 of the 104 normal minutes.
- **Uncertainty:** recall and precision get Wilson 95 % intervals. Unlike p ± 1.96·se, these stay within 0–100 % and are not a single point at 0 % or 100 %. Median and p90 use linear interpolation between the closest ranks, as NumPy does by default.
- **The campaign:** `task chaos:campaign -- --count 24`, with the default gaps of 300–600 s.
  - A campaign draws faults in shuffled rounds, each scenario once per round (ADR 0031), so 24 faults is 4 rounds: each of the 6 scenarios runs 4 times.
  - That takes about 3.8 hours: 40 minutes of faults and 25 quiet gaps.
  - The seed is recorded, so the same campaign can run again after a change.
- **One clock:** the detector and the correlator run in Compose, with chaos-controller and the shop, so every wall clock is Docker Desktop's VM's. A negative time-to-detect means two clocks disagree, and the page warns about it.

## Consequences

- One command evaluates any campaign again: after retraining, after a threshold change, or with another `--margin`. Phase 8's gate ("beat the champion without more false alarms per hour") can reuse it.
- A fault's symptoms that join an incident opened earlier still count as caught, and that incident is not a false alarm. Its time-to-detect is when the fault's own first anomaly joined it.
- Credit is by time overlap, not by cause. An unrelated anomaly that happens to meet a fault's span counts as a signal of it. With whole minutes, the minute containing an injection can be credited for an alert caused just before it. This is rare with quiet gaps of 5–10 minutes, but it is a known optimism.
- The margin trades recall against false alarms: a longer one credits more late symptoms and calls fewer incidents false alarms. The page states the margin used, and `--margin` shows how sensitive the numbers are.
- Severity is reported, not judged: there is no ground truth for how bad a fault "should" look.
- The time for Discord to deliver a message is not measured. The notifier sends within `NOTIFY_EVERY_S` (5 s) when Discord is healthy (ADR 0042).
- Running everything in Compose costs RAM: the stack's memory limits add up to about 5 GB. It also means building the detector's and the correlator's images locally once.

## Alternatives considered

- **Match by when the incident opened** (an incident opened during the fault's span): this calls a fault missed when its symptoms join an incident that was already open, and it depends on how far behind the detector was.
- **Score minutes instead of incidents** (precision and recall over service-minutes): the window model's dev set already does this (ADR 0033). The plan asks about incidents, which is what a person on call sees, and minute counts reward long faults.
- **Time-to-detect to the detector's `detected_at`:** this leaves the correlator out. The difference is small, but `joined_at` is when the incident exists.
- **Normal hours = the campaign's hours minus the faults' spans:** this counts time the detector was not watching, which would flatter the false-alarm rate.
- **Bootstrap intervals:** with a proportion and about 20 trials, Wilson's closed form is standard and needs no resampling.
- **Run the detector and the correlator on the laptop** (no image build): Windows's clock and the Docker VM's can drift apart, after sleep especially, and time-to-detect would mix them.
