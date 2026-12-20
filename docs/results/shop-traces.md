# The shop's trace model

<!-- Written by `task ml:train-shop` from ml/data/models/shop_traces/report.json; do not edit by hand. -->

Each request's trace as a **pattern**: its lines' keys, sorted (which lines it wrote and how many of each). The known-pattern lookup is deployed; LogBERT-lite is trained on the same patterns for comparison. Why: [ADR 0034](../adr/0034-shop-trace-model.md).

## Training

- **Baseline:** 2026-12-16T14:35:00+00:00 to 2026-12-17T14:25:00+00:00; held out from 2026-12-17T08:31:00+00:00 (the window model's split).
- **Traces:** 163,409 train, 52,610 held-out normal, 1 unusual (an error line), 504 skipped (next to a gap or the period's ends).
- **Known patterns:** 15, made of 32 keys. The held-out normal traces have 15 patterns. In time order instead, 1 of them would be a sequence never seen in training.
- **LogBERT-lite:** trained in 50 s on the CPU; alerts on a line never seen, or a surprise of 8.49 or more (just above every held-out normal trace).

| Model | Held-out normal traces that alert |
| --- | --- |
| Known patterns | 0 of 52,610 |
| LogBERT-lite | 0 of 52,610 |

| Unusual trace | Errors | Lines | Known patterns | LogBERT-lite |
| --- | --- | --- | --- | --- |
| 2026-12-17T10:42:31.383000+00:00 | 4 | 10 | alert | alert |

## Made-up faults

Held-out normal traces of 2 lines or more, changed on purpose. The share that alert:

| Change | Known patterns | LogBERT-lite |
| --- | --- | --- |
| one line missing | 100% | 100% |
| one line written twice | 100% | 100% |
| one line replaced by a line never seen | 100% | 100% |
| the second half missing | 100% | 100% |

## Real faults (the dev set)

The chaos checks of 2026-12-16, 09:47 to 10:48 UTC: 4,527 traces, of which 912 overlap no fault. A fault is caught when a trace labelled with it alerts. Faults with no labelled trace are not listed.

| Fault | Scenario | Status | Traces | Alerting, known patterns | Alerting, LogBERT-lite |
| --- | --- | --- | --- | --- | --- |
| 1 | payments_crash | ended | 312 | 5 | 5 |
| 2 | db_outage | ended | 84 | **missed** | **missed** |
| 3 | slow_payments | stopped | 304 | 6 | 6 |
| 4 | db_outage | aborted | 86 | **missed** | **missed** |
| 5 | memory_leak | ended | 605 | 1 | 1 |
| 6 | memory_leak | ended | 971 | 1 | 1 |
| 7 | db_latency | ended | 552 | 28 | 28 |
| 9 | payments_crash | ended | 386 | 10 | 10 |
| 10 | db_outage | ended | 167 | **missed** | **missed** |
| 11 | memory_leak | ended | 148 | 10 | 10 |

| Model | Faults caught | Alarms outside faults |
| --- | --- | --- |
| Known patterns | 7 of 10 | 1 (10:04:17) |
| LogBERT-lite | 7 of 10 | 1 (10:04:17) |
