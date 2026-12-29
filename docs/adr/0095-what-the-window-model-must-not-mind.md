# 95. What the window model must not mind, and what it must always notice

- **Status:** Accepted. Changes the model of [ADR 0033](0033-shop-window-model.md).
- **Date:** 2026-12-29

## Context

On Kubernetes the window model called 77 % of the storefront's minutes unusual, and an incident there never ended ([ADR 0094](0094-the-cluster-on-the-laptop.md)). Half of the storefront's answers took 0.70 ms there, and 0.46 ms in Compose. Nobody would notice that.

**The cause.** The model divides every number by how much it varied in training. This makes counts and milliseconds comparable. The storefront's median answer time varied by only 0.062 ms, so a quarter of a millisecond counted as nearly four times the usual variation, and that alone was enough for an alarm. In the other two services the same number varies by 16 and 42 ms, and they had no such trouble.

It was not only Kubernetes. In 30 hours of normal traffic in Compose that the model had never seen, 145 of the storefront's 1,785 minutes alarmed (8.1 %).

**Correcting only that was not enough.** Two faults had been noticed because of this oversensitivity, not because the model understood them:

- **A silent storefront.** Its median "fell" from 0.33 ms to 0, which looked enormous. A silent shop-payments had never been noticed at all, which ADR 0033 records as a weakness.
- **A memory leak.** It kills the storefront, which starts again. The only sign in the logs is one line that normal running never has, `storefront starting`. It added 1 point to a score that needs 4.3.

## Decision

The model keeps its form, one PCA residual per service. Four things change:

| What                                                      | Before             | Now                                       |
| --------------------------------------------------------- | ------------------ | ----------------------------------------- |
| How much a request time counts as varying                 | as in training     | as in training, but at least 5 ms         |
| The threshold                                             | from the baseline  | from the baseline, but at least 1         |
| A minute without a line, or with a line never seen before | scored like others | always alarms, if no normal minute had it |
| Share of the normal variation that the components explain | 95 %               | 97 %                                      |

- **At least 5 ms.** The median must then move by about 10 ms to raise an alarm by itself. That is far below what a person notices, and far below what the faults add, which is hundreds of milliseconds. Only the storefront's median is affected: every other request time varies by more than that.
- **A threshold of at least 1,** which is one usual variation of one number. No service needs it today; their thresholds are 2.0, 2.0 and 4.3. A service whose minutes are as regular as clockwork would get one near 0, and then a fraction of a millisecond would alarm after all. A test with made-up data did exactly that.
- **Always alarms.** For each service, training looks whether any normal minute was silent, and whether any held-out one had a line that training did not know. If none did, such a minute scores the threshold on top. All three services have both rules. In about 6,400 normal service-minutes, a new line appeared only when a service was starting or stopping, or with a real error. The trace model has always worked this way: one unknown pattern alarms.
- **97 %.** The storefront's components have nearly equal shares up to the tenth (2.8, 2.6, 2.5 %), then drop to 0.9 %. With the correction, 95 % would cut between the ninth and the tenth, double the threshold, and hide smaller faults. 97 % cuts at the drop. The other two services keep the same four components.

**All of it is inside the model file.** The two rules are part of the ONNX graph, so a score above the threshold still means an alarm, on the dashboard too. The detector did not change, and it can still load the older versions, so going back is possible.

## What was checked

### Traffic the model had not seen

30 hours of Compose, 23 to 24 December:

| Normal minutes that alarm | Before       | Now       |
| ------------------------- | ------------ | --------- |
| shop-storefront           | 145 (8.1 %)  | 6 (0.3 %) |
| shop-orders               | 57 (3.2 %)   | 58        |
| shop-payments             | 6 (0.3 %)    | 6         |
| Minutes with any alarm    | 177 of 1,789 | 61        |

The alarms of shop-orders are right. In those minutes an order took 180 ms instead of 110, because the laptop was busy.

### Faults

- **The recorded minutes of campaign 4** ([ADR 0044](0044-model-behaviour-tests.md)): all six faults give exactly the verdicts the live detector gave. The known false alarm is gone.
- **The labelled test set** has 10 of 12 faults instead of 11. The lost one is a memory leak whose restart fell into the next fault's minute. Its own minute showed nothing but a median of 0.62 ms.
- **A silent minute, or one new line,** now alarms in all three services. Before, a silent shop-payments did not.

### On Kubernetes

The platform ran on the cluster of `task k8s:up` with the new model. The browser's chaos test passes there now: the outage was detected 25 s after its start, and the incident ended 198 s after the fault was healed. With the old model it had not ended after 15 minutes.

A campaign of 12 faults in the cluster followed (seed 107, 77 minutes). 11 were detected, half of them within 34 s.

- **The one missed** was a database outage of one minute in the simulated night. There were one to three shoppers a minute, and none of them ordered. No line mentions the outage, so no model could find it.
- **One of the 22 normal minutes alarmed,** at 1.6 times the threshold, and opened a false incident. The answers were as quick as always. It was the shoppers: 28 new carts and only 4 checkouts, where the minutes around it had 11 to 15. Such chance minutes remain, as in Compose, where there are 6 in 1,785.

### Planted mistakes

42 mistakes were planted in the training code, one at a time. Four were missed at first and have a test now: in the made-up data every threshold was exactly 1 and every service had both rules.

Five models were trained wrongly on purpose, and the detector's tests with real minutes had to refuse them. They refuse the four that lack a correction or have half of it. The fifth, with 95 % instead of 97 %, only alarms a little more often, which those few minutes cannot show.

## Consequences

- **The model can move to another machine** without training again, as long as its answers take milliseconds and not tens of them.
- **Every restart alarms,** also a planned one, since a starting service writes lines that normal running does not have. This was already so for most restarts. A new version of a service that writes a new kind of line will alarm until the model is trained with it.
- **A single strange request alarms** if nobody ever made one like it in the baseline, such as an order number that does not exist. The trace model did that already. If the shop is ever open to the internet, robots would cause this all day, and both models would need an answer to it.
- **Twice the usual traffic alarms less often:** in 13 % of the storefront's minutes instead of 67 %. ADR 0033 counts those as false alarms.
- **The quality gate records 10 faults,** not 11 ([ADR 0083](0083-quality-gate-for-the-models.md)).
- **The trace model stays at its version.** Training it again gave the same patterns.

## Alternatives considered

- **Only one of the first and the last change:** each alone hides the 0.24 ms, but both are needed.

  | The storefront's model | Every request 2 ms slower: minutes that alarm | 5 ms slower | Normal minutes that alarm |
  | ---------------------- | --------------------------------------------- | ----------- | ------------------------- |
  | 97 % only              | 85 %                                          | 100 %       | 11 of 1,785               |
  | At least 5 ms only     | 0 %                                           | 1 %         | 31                        |
  | Both                   | 0 %                                           | 0 %         | 6                         |

- **Train again on Kubernetes:** it would fit that cluster and fail on the next machine. A day of data for each place, to learn a number that does not matter.
- **Leave the median out:** simple, and it catches the same faults of the test set. But then nearly nothing alarms when every request is 100 ms slower: 19 % of the storefront's minutes and none of the others, instead of 99 to 100 %.
- **Logarithms of the times:** 0.46 to 0.70 ms is still 2.4 usual variations, and a machine half as fast would alarm all the time.
- **A higher threshold:** it would have to be so high that real faults go unnoticed.
- **A second score inside the components** (Hotelling's T², as ADR 0033 suggested for silence): it finds silence, but adds a second threshold and new false alarms, for what two plain rules say exactly.
- **The rules in the detector:** then a score below the threshold could alarm, and the dashboard's line would no longer explain the alarms.
