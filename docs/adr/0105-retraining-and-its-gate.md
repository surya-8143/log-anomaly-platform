# 105. A new model has to beat the old one before it may judge

- **Status:** Accepted
- **Date:** 2026-12-30

## Context

The two live models know the shop as it was on the day they were trained: the window model (what a normal minute of a service looks like, [ADR 0033](0033-shop-window-model.md)) and the trace model (which lines a normal request writes, [ADR 0034](0034-shop-trace-model.md)). The shop changes, so they are to be trained again every week (task 12.3), from the minutes that the detector keeps ([ADR 0104](0104-training-data.md)).

A new model is not always a better one. It may have learned from an outage that nobody noticed, or from too little data. So the plan asks for a gate: a better F1 than the model that runs, no more false alarms, and fast enough.

Some questions were open: what counts as a false alarm, on which minutes the two are compared, and what a model may learn from.

## Decision

**`logad retrain`** (`task ml:retrain`) trains a **challenger** for each model and compares it with the **champion**, the version that runs. Each model is decided by itself.

**1. The minutes are split.**

| Part           | Which minutes                                      | For                       |
| -------------- | -------------------------------------------------- | ------------------------- |
| Training       | the older three quarters, if normal                | the challenger            |
| Ordinary       | the newest quarter, without chaos faults           | counting false alarms     |
| Around a fault | the last 24 faults, each with 10 minutes before it | what is found, and missed |

The challenger is never trained on a minute of the last two parts. In the weekly run the champion has not seen the newest quarter either: it was trained at least a week earlier. If it did see some of it, that only makes it harder to beat.

**2. Both judge the same minutes,** from the files the detector loads, with ONNX Runtime.

- **F1** weighs the faults caught, the faults missed, and the quiet minutes around them that alerted. A fault counts once, however many of its minutes alerted.
- **False alarms an hour** are the minutes of ordinary traffic that alerted. Minutes in incidents count too: every alert of the champion opens an incident, so without them the champion would never have a false alarm.
- **The time of a verdict** (a service's minute, or a request) is measured. 95 % must take less than 1 ms.

**3. The challenger passes if it is as good in both numbers, better in one of them, and fast enough.** The plan asked for a better F1. But a champion that catches every fault without a false minute could then never be replaced, even by a model with half the false alarms.

**4. Every challenger is registered in MLflow** with its marks, the champion's, and the decision in words. Only one that passed gets the alias `challenger`. The alias `champion` is not moved here: 24 hours beside the champion come first ([ADR 0106](0106-shadow-mode-and-promotion.md)).

**5. Too little data is an answer, not an error:** at least 18 hours of normal training minutes, 4 hours of ordinary traffic and 6 faults of chaos. The command then says what is missing, and trains nothing.

**The minutes of a minor incident are normal.** This changes ADR 0104 and the plan, which left out every incident. An incident is minor when it has no error line and no silent service ([ADR 0041](0041-incident-correlator.md)). The reason is in the next part.

## What was checked

Tried on 28 recorded hours of ordinary traffic and the 9 whole faults of the chaos checks of 16 December. The champion is the model that runs on the laptop today.

**Which incidents to leave out** (window model, 7 hours of ordinary traffic, every fault caught in each case):

| Left out of the training              | F1 (champion 0.900) | False alarms an hour (champion 5.5) | Gate   |
| ------------------------------------- | ------------------- | ----------------------------------- | ------ |
| Every incident                        | 0.900               | 5.5                                 | no     |
| Those with errors or a silent service | 0.947               | **2.4**                             | passes |
| None                                  | 0.947               | 2.4                                 | passes |

Of the 80 incidents in those hours that chaos did not cause, 75 were minor: a busy laptop, not a broken shop. If they are left out, the new model never sees the minutes that the old one got wrong, and gets them wrong again. For the trace model it is worse: a pattern it does not know always opens an incident, so it could never learn a new one.

**A shop that was changed:** with one new line in every order, the champion alerted in 54 minutes of every hour. Both challengers had learned the new line and passed (2.4 and 0.4 false alarms an hour). Nobody had to say that the change was on purpose, because the incident had no errors.

**A model that learned from outages** that nothing had recorded (made-up traffic) missed faults in the exam, and was turned down.

**Four weeks of data** take about 8 seconds and 1 GB of memory at most.

**A first version counted incidents, not minutes.** Then a champion that alerts all the time has one long incident, which meets every fault: a perfect F1, and hardly a false alarm. That was found by trying the changed shop.

**Planted mistakes:** 66, one at a time. Four were missed at first, and the tests now find them: minutes that are not normal counted as hours of training, a score exactly at the threshold, the measured time in seconds, and `--incidents-are-normal` without any effect.

## Consequences

- **The models can follow the shop by themselves,** and a bad week of data cannot replace a good model.
- **A slow decline without errors is learned as normal.** If every answer takes a little longer each week, no fault of chaos shows it. The drift alerts ([ADR 0103](0103-drift.md)) are there for that.
- **A change that writes new errors** needs a person to say so: `--incidents-are-normal --since <time>`.
- **Without chaos there is no retraining.** At least 6 faults must lie in the last four weeks, from a campaign or from visitors of the Chaos Lab.
- **The gate is careful by design.** With few faults or few hours, chance decides between two models that are equally good. Then the old one often stays, which does no harm.

## Alternatives considered

- **F1 by the minute.** A model lost points for alerting in 13 instead of 14 minutes of the faults that it had caught anyway.
- **F1 by the incident,** as in the chaos evaluation ([ADR 0043](0043-chaos-evaluation.md)): see the first version above.
- **One decision for both models together.** A better trace model would wait for a better window model.
- **A person marks each incident as right or false.** The best source of what is normal, and a possible next step. But a weekly retraining should not wait for it.
- **Only the last campaign as the exam,** as planned. Single faults say as much, and on the server visitors start them.
