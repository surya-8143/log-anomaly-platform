# 103. Three numbers say when the shop has moved away from what the models learned

- **Status:** Accepted. Adds the template mix that [ADR 0067](0067-templates-models-drift.md) left for later, to the model of [ADR 0095](0095-what-the-window-model-must-not-mind.md) and the alerts of [ADR 0093](0093-prometheus-and-grafana.md).
- **Date:** 2026-12-30
- **Since [ADR 0104](0104-training-data.md)** the lines are read back after a restart too, not only the scores.

## Context

The models learned what is normal from one day in December. The shop goes on changing: a new version writes other lines, a database gets slower, customers behave differently. A model that is not trained again then judges by a normal that no longer exists. Nothing says so. There are only more and more false alarms, and each looks like an incident.

Phase 12 trains the models again by itself. Somebody has to say when that is needed.

## Decision

**Three numbers, each with an alert and a panel in Grafana's second dashboard:**

| Signal                       | What is compared                                                                     | Alert                   |
| ---------------------------- | ------------------------------------------------------------------------------------ | ----------------------- |
| New kinds of lines           | How many templates log-ingestor knows, now and a day ago                             | 5 or more, for 2 hours  |
| The mix of a service's lines | Each kind's share of the lines of the last hour, and of the training data            | above 0.01, for 3 hours |
| A service's scores           | The scores of the last 6 hours, and those of the normal minutes held out in training | above 0.1, for 1 hour   |

**The last two are Jensen-Shannon divergences:** 0 if both sides are the same, 1 if they have nothing in common. If 2 of 100 lines are of a kind that the model never saw, that gives 0.01.

**The detector computes them** (`drift.py`). It is the one program that sees every line's kind and has the model. So the model file now says what was normal: how many lines of each kind the training had, and how its own scores of normal minutes are spread, in ten parts. The models themselves are the same as before, byte for byte. A version without these numbers still loads and only has no drift.

**An hour for the lines, six for the scores.** The demo shop's whole day passes in one hour, and its nights have another mix than its evenings, so less than an hour would show the time of day. A score is only one number a minute, and 60 of them differ from any other 60 by chance: normal hours reached 0.14.

**Until the time is full there is no number,** instead of a wrong one. After a restart the scores are read back from the database. The lines take an hour again, as they are not stored by minute.

**The detector does not know what was a fault,** so an outage moves the numbers too. That is what the waiting times are for: a campaign of faults takes 77 minutes, and does not set off an alert.

## What was checked

**28 hours of recorded traffic from a week after the training,** with no faults in it:

| Service         | Mix, highest | Scores, highest |
| --------------- | ------------ | --------------- |
| shop-orders     | 0.0033       | 0.044           |
| shop-payments   | 0.0027       | 0.017           |
| shop-storefront | 0.0007       | 0.015           |

The 0.044 is a real shift and not chance: the laptop was busy that day, and orders took longer. The limits are about three times and twice the highest.

**The same hours, all with one thing changed on paper.** Half of the time the numbers were at least this high:

| Change                                    | Mix       | Scores | Minutes that alarm |
| ----------------------------------------- | --------- | ------ | ------------------ |
| None (storefront, payments, orders)       | as above  | 0.01   | 0.6, 0.5, 3.6 %    |
| Storefront: every answer 5 ms slower      | no change | 0.63   | 0.9 %              |
| Payments: every answer 20 ms slower       | no change | 0.29   | 17 %               |
| Orders: every answer 20 ms slower         | no change | 0.15   | 7 %                |
| Storefront: twice as many checkouts       | 0.010     | 0.27   | 46 %               |
| Orders: a new line in 1 of 20 requests    | 0.012     | 0.18   | 53 %               |
| Orders: health checks come twice as often | 0.017     | 0.66   | 53 %               |

The second row is what this is for: the scores say it before the false alarms begin. And no change of an answer's time shows in the lines, so both numbers are needed.

**The recording played through the detector, with a change after 14 hours:**

| Change                          | What happened                                          |
| ------------------------------- | ------------------------------------------------------ |
| None                            | No alert in 28 hours                                   |
| Each order writes one more line | Lines: alert after 3 h 4 min. Scores: after 3 h 23 min |
| Orders 50 ms slower             | Scores: alert after 5 h 25 min                         |
| Orders 20 ms slower             | 0.106 at most, and not for an hour: no alert           |
| Orders fails for 77 minutes     | Lines 0.33, scores 0.06: no alert                      |

**Planted mistakes:** 65, one at a time. One was missed at first: a score on the edge of two parts counted in the wrong one, and the test had two equal parts.

## Consequences

- **An alert is a question, not a verdict.** Has the shop changed for good? Then the models need training again. If it was a mistake in the shop, that should be corrected.
- **A small shift is not noticed,** like the 20 ms above. It also costs less: about 5 more false alarms in 100 minutes.
- **An alert comes hours after the change.** The incidents come within a minute, as always. The drift explains why they do not end.
- **It fits a shop whose day passes in an hour.** With a real day of 24 hours, the nights would count as drift. Then the lines need a span of a day (`LINES_OVER`), and have to be read back after a restart.
- **The shop's models have a new version,** 4 for the windows. Whoever has version 3 runs `task ml:train-shop` and `task ml:register-shop`.
- **The first day has no alert about new kinds of lines,** as all of them are new then.
- **Still nobody is told of an alert.** They are on Grafana's first dashboard ([ADR 0093](0093-prometheus-and-grafana.md)).

## Alternatives considered

- **Population stability index,** the usual number for this: it has no highest value, and is infinite as soon as a kind of line is on one side only, which is just the case that matters.
- **Counting the alarms:** simple, but late, and it cannot tell an outage from a model that no longer fits.
- **Leaving out the minutes with a fault:** the dashboard's drift chart does. But the alerts must also work where nobody writes down the faults.
- **Computing it in the API from the stored counts:** the API can have three copies, and would have to load the models too.
- **A limit for each service, learned in training:** the three services are close enough together, and one limit can be explained.
- **Storing each minute's lines, so that a restart loses nothing:** 12.2 does that, for the training.
