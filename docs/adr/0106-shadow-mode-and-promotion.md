# 106. A new model watches silently for a day before it may alert anybody

- **Status:** Accepted. Adds a table to [ADR 0036](0036-anomalies-and-detector-tables.md) and five kinds of events to [ADR 0046](0046-model-events.md).
- **Date:** 2026-12-30

## Context

Every retraining gives the new models an exam ([ADR 0105](0105-retraining-and-its-gate.md)). A version that beats the running one in it gets the alias `challenger` in MLflow. That alone should not let it alert people at night:

- **The exam is about the past.** The shop may have changed since.
- **It was taken in another program.** `logad` trained the model and also marked it. The detector has never run it.

So the plan asks for 24 hours in _shadow mode_: the challenger judges the live traffic, and nobody hears of it. Then it takes over, or not, and the detector switches without a restart.

## Decision

**1. The detector lets the challenger judge the same minutes.** Every 30 seconds it asks MLflow for the alias `challenger` of both models, as it does for `champion` ([ADR 0038](0038-detector-models-from-the-registry.md)). A new version is fetched, checked and put on trial.

- It gets each minute **after everything else is done with it**: the champion's alerts are stored and sent, and the lines are marked as read.
- It gets the minute in the form that is kept for the training ([ADR 0104](0104-training-data.md)): the kinds of lines, counted. The champion judges that same form again, so both answers come from the same data and the same code.
- What the two say is one row in the new table `detector.shadow_minutes`: how much was judged, and how many alerts each of them would have made. **No alert is made of it.**

**2. Whatever goes wrong with a challenger, detection goes on.** A version with broken files, for another length of minutes, or that fails while it judges is refused. Its trial is over, and the reason is stored.

**3. `logad promote`** (`task ml:promote`) decides once a challenger has judged 24 hours of minutes beside **today's** champion.

| What happened                                                                | Then                                                    |
| ---------------------------------------------------------------------------- | ------------------------------------------------------- |
| It caught as many chaos faults, had no more false alarms, and is fast enough | It gets the alias `champion`. The detector swaps to it. |
| It was worse in one of them, or the detector refused it                      | It loses the alias `challenger`. The champion stays.    |
| Fewer than 24 hours so far                                                   | Nothing. The command says how many hours there are.     |

**Fast enough** means 10 ms for a verdict here, and 1 ms in the exam. The exam judges thousands of minutes in a row. The detector judges once a minute, on a computer that did other things since, and that alone makes a verdict about ten times slower (measured below).

The challenger only has to be **as good**, not better: it was better in the exam already, and one day may have no fault at all. False alarms are counted as in the exam: every minute that alerted and meets no chaos fault.

**4. The whole way of a version is in `detector.model_events`,** and so on the dashboard's Models page: `passed` or `rejected` (the exam), `shadow` (the trial began), `promoted` or `dropped` (and why), then the detector's own `swapped`. `logad` writes its decisions there itself. Until now only the detector wrote to this table.

**5. The event is stored only if the alias was really moved.** Both happen in one database transaction, which is undone if MLflow fails. The alias `challenger` is taken away last, so a run that was cut short is finished by the next one.

## What was checked

**On the laptop's own traffic:** a new window model (version 5), trained on recorded hours, has judged beside version 4 since 29 December, 22:06 UTC. In the first 41 minutes the laptop was busy with tests, and there was no chaos fault. Version 4 raised false alarms in 14 of them, and version 5 would have in 4. Only those of version 4 were sent. A verdict took 0.34 ms (the median; 1.4 ms at most), and 0.04 ms in the exam. The detector used 75 MB of its 256 MB. The 24 hours were not over when this was written.

**The whole way, with a real MLflow, Postgres and Redpanda** (`test_service.py`): two challengers judge beside their champions while the detector runs. One is calmer and is promoted: the running detector switches to it between two minutes and loses no line. The other would alert about nearly every request and is dropped. The alerts that were sent are the champions' only.

**What a challenger says is what the detector would have found with it:** on minutes with faults, the counts are the same as the core's, minute by minute.

**Planted mistakes:** 86, one at a time. Four were missed at first: a challenger that failed was asked again in the next minute, one that failed ended the other model's trial as well, the wrong alias was followed, and another version's refusal was counted. Their tests were made stronger, and now all 86 are noticed.

## Consequences

- **A bad model never wakes anybody.** At worst it is on trial for a day.
- **The Models page tells the story of each version,** with the reasons.
- **Somebody has to run `task ml:promote`** on the laptop. In a cluster a job does it every hour ([ADR 0107](0107-the-retraining-by-the-clock.md)).
- **24 hours means minutes that were judged.** On a laptop that sleeps at night it takes longer than a day.
- **A new champion starts the trial again,** as the challenger has to be as good as that one.
- **A real outage counts against both models.** Its minutes are "false alarms", as no chaos fault explains them. The one that noticed it for longer has more of them, and may lose. A person can still set the alias by hand.
- **Clients of the API see five new kinds of events.** That is a breaking change by our rules and is noted in `contracts/openapi-accepted.md`. An older dashboard tab shows an empty cell for them.

## Alternatives considered

- **Without the detector:** a day later, `logad` could let the challenger judge the minutes that were kept anyway. That is less code. But the first program to run the new model for real would then be the one that alerts people.
- **Two detectors,** one for each model. Twice the memory, and a second reader of every line.
- **Judging each line with both models,** in the middle of the detector's work. A mistake there could change or delay real alerts.
- **It must win again.** On a quiet day both have nothing to show, and no model would ever be replaced.
- **Giving the new model a part of the traffic** (a canary). A model has to see a whole minute of a service, so there is no part to give.
