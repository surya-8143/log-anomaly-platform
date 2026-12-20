# 34. The shop's trace model: known patterns, compared with LogBERT-lite

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

Task 5.3 (a) trains the **trace model**: which lines a normal request writes, through every service it calls. The plan named LogBERT-lite (ADR 0012), the model trained on HDFS's block sessions. The detector (task 5.4) will check each finished trace live and alert on unusual ones.

The data is the window model's (ADR 0033), from `logad export` (ADR 0032). A trace is one request's keys (`service | level | template`, plus `method route status` for request lines) in time order.

- **The baseline:** 24 h of normal running, 2026-12-16 14:35 to 2026-12-17 14:25 UTC: 216,524 traces. They are short and few in kind. 153,293 have a single line (a page view, a health check), the longest (a checkout) has 10, and only 55 different sequences occur.
- **The dev set:** the chaos checks of 2026-12-16, 4,527 traces, the only labelled data until task 5.6's campaign.

Two facts about these traces decided the design:

1. **Their order is not reliable.** The lines of one trace are stamped by different processes.
   - A called service writes its "request completed" line after it has sent its answer, so its caller may write first. Lines within the same millisecond come out in either order.
   - The clock of Docker Desktop's VM can step between two lines. A held-out checkout at 09:22:09 UTC has the storefront's "checkout started" and shop-orders' "order created" stamped last, after the payment.
2. **A fault changes which lines a request writes, not their order:** a 503 instead of a 201, a "database error", a "checkout failed".

A first prototype used LogBERT-lite as on HDFS: keys in time order, and an alert when more of a trace's lines are missed (not among the top g guesses) than in any held-out normal trace. It was blind. For every g from 1 to 16, none of the changed traces (a line missing, the second half missing, two lines swapped, a line never seen) scored above the held-out maximum. Normal traces that came out in an unusual order scored as high as broken ones: the checkout with the clock step had the most misses of all held-out traces.

## Decision

**A trace's pattern is its keys, sorted:** which lines it wrote, and how many of each, but not in which order. **The deployed model is a lookup of the patterns of normal training traces: a trace alerts when its pattern is not one of them.** LogBERT-lite is trained on the same patterns and reported alongside, for comparison only, as Isolation Forest is for the window model.

The code is in `ml/src/logad/shop_traces.py`; `task ml:train-shop` trains it after the window model, and DVC runs it as the stage `shop_traces`.

### Which traces do what

The split is the window model's (`shop_windows.roles`): the first 75 % of the baseline's minutes train, the rest is held out.

- **Train:** a trace that starts before the cut: 163,409.
- **Held out:** a normal trace that starts after it: 52,610. They count false alarms, and set LogBERT-lite's threshold.
- **Unusual:** a trace with an error line, anywhere in the baseline. It is not assumed normal, so it never trains, and it is reported. The baseline has 1: the orders-db timeout at 10:42:31 UTC (4 error lines of 10). Both models alert on it.
- **Skipped:** 504 traces that are labelled with a fault, or that start or end in a minute next to a gap or at either end of the period (they may have been cut short).

### The deployed model

The training traces have **15 patterns**, made of 32 keys. The held-out traces have the same 15, so none of them alerts.

`ml/data/models/shop_traces/traces.json` (gitignored, made by the stage) is what the detector reads. It holds:

- the rules, in words: `pattern_rule` and `alert_rule`;
- the keys, and each pattern with how many training traces had it;
- the baseline's period and the sha256 of its traces file;
- the git commit.

`report.json` holds everything else, including LogBERT-lite's results.

### LogBERT-lite, for comparison

LogBERT-lite (ADR 0012), with smaller settings for the CPU: 2 layers of width 64, trained for about a minute. It learns from the training patterns, each drawn as often as it occurs. It hides each line of a trace in turn and guesses it from the others.

- A trace's **surprise** is the sum, over its lines, of −ln p: how unlikely the model found each true line.
- It alerts on a line never seen in training, which it cannot guess, or on a surprise at or above a threshold. The threshold sits just above every held-out trace's surprise, at 8.49 (`threshold_above`, as in ADR 0033).

### What each model can notice

**Probes** change every held-out trace of 2 lines or more on purpose, in the middle of its time order (`PROBES`). The [results](../results/shop-traces.md), made by every run, give the share that alert:

| Change                                 | Known patterns | LogBERT-lite |
| -------------------------------------- | -------------- | ------------ |
| one line missing                       | 100 %          | 100 %        |
| one line written twice                 | 100 %          | 100 %        |
| one line replaced by a line never seen | 100 %          | 100 %        |
| the second half missing                | 100 %          | 100 %        |

### The dev set

A fault is caught when any trace labelled with it alerts. The labels give a row overlapping two faults' spans to the latest one (ADR 0032). The two models give the same counts for every fault:

| Model          | Faults caught | Alarms outside faults |
| -------------- | ------------- | --------------------- |
| Known patterns | 10 of 13      | 1 (10:04:17)          |
| LogBERT-lite   | 10 of 13      | 1 (10:04:17)          |

That count overstates what traces see, because the checks were run by hand. The results page lists the lines never seen in training behind each fault's alerts, and they show what each alert came from:

| What alerted                                                                                                                                         | Faults                                                             |
| ---------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| Requests that failed while the fault ran: database errors, 503 and 504 answers, payments cut short (499)                                             | 2, 4, 10, 13 (`db_outage`), 7 (`db_latency`), 12 (`slow_payments`) |
| A cart lost when the leak killed the storefront (carts live in its memory): a 404, 2 s after its restart                                             | 6 (`memory_leak`)                                                  |
| Not the fault: requests straight to shop-orders (`GET /orders/{order_id}`, answered 400 or 404), which the shop's traffic never sends                | 1, 3                                                               |
| Not the fault: a cart lost when the whole stack was restarted at 09:55:50, inside fault 5's margin (all three services at once, which no fault does) | 5                                                                  |
| Nothing                                                                                                                                              | 8, 9 (`payments_crash`), 11 (`memory_leak`)                        |

**Counting only alerts the faults caused, traces caught 7 of 13 faults:** every fault that made requests fail, and a leak only once it killed the storefront. The crashes left no trace: shop-payments was running again about a second after each kill, and no checkout ran into it. The one alarm outside faults is another direct `GET /orders/{order_id}` (a 404). The window model sees crashes through restarts and missing lines (ADR 0033).

### Why the lookup, when the two tie

On sorted patterns, the two models agree on every held-out trace, probe and dev trace. The lookup is deployed because it is simpler and exact:

- **Nothing to tune.** It has no threshold, so no result depends on how odd the held-out data happened to be.
- **Nothing to run.** The detector needs a set of 15 patterns: no PyTorch, no ONNX file, no export to check.
- **An alert explains itself:** this request wrote a line, or a mix of lines, that no normal request wrote, and the detector can say which lines are new.

LogBERT-lite's strength is judging sequences it has never seen. Here every normal trace has one of 15 patterns. A broken checkout is one line away from a normal one, so the lookup's exactness is the point.

## Consequences

- **The plan changes.** Task 5.3 (a) now reads "known patterns of normal traces, compared with LogBERT-lite", and links here.
- **The detector (5.4) must build the same pattern:** each line's key as `logad export` builds it (ADR 0032), the trace's keys sorted, then a lookup in `traces.json`.
  - **It must also wait for a trace to finish.** A trace checked before its last line arrives looks cut short, and alerts. When a trace counts as finished (seconds after its last line, or at its entry service's "request completed") is task 5.4's call.
- **Every trace with an error line alerts,** since no training trace has one. On the dev set, 53 of the 62 alerting traces are such traces.
- **A new kind of normal request alerts until the model is retrained:** a new route, a new status code, a new client mistake. The dev set's direct `GET /orders/{order_id}` requests are such a case (above). A new baseline means a new export, then `task ml:train-shop` and `task ml:register-shop`.
- **Task 5.6's campaign must run with nothing done by hand:** no requests straight to a service, no restarts. The detector cannot tell them from faults: on the dev set they made 8 of the 62 alerting traces.
- **Anything seen in training is accepted, however rare.** The counts are kept in `traces.json`, so a later rule could treat rare patterns apart.
- **Repeats count.** A line written twice makes a new pattern. A service that retried a request would alert; the shop does not retry.
- **Traces cannot see time or silence.** A slow request writes the same lines, and a crashed service is seen only through requests that run into it. The window model covers both (ADR 0033); the trace model adds which request failed, and how.
- **LogBERT-lite trains on every run** (about a minute of CPU), only for the comparison. It is never exported, so nothing new is downloaded and the detector needs no model runtime for traces.

## Alternatives considered

- **LogBERT-lite on keys in time order, as on HDFS:** blind, as the prototype showed (above).
- **Keys in time order, but per service** (each service's lines in time order, the services in a fixed order). This gave 24 training sequences instead of 15: the clock step and same-millisecond lines also reorder lines within one service. LogBERT-lite's surprise flagged 49 % of checkouts with one line dropped at a threshold above every held-out trace. With a threshold that allowed one held-out alert an hour (4 alerted), it flagged 80 %. A lookup of the same sequences flagged 100 % with none.
- **A lookup on keys in time order:** 1 of the 52,610 held-out traces (the checkout with the clock step) would alert. Its 53 training sequences hold the same lines as 15 patterns, so the extra ones are only orders that happened to occur, and a race never seen before would alert.
- **LogBERT-lite on sorted patterns, deployed:** it ties with the lookup on every measure here, at the cost of a threshold, an ONNX export and a model to run.
- **DeepLog** (next-line prediction, ADR 0009): it predicts each line from the ones before it, so it needs the reliable order these traces lack.
