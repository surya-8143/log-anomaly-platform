# The shop's trace model

<!-- Written by `task ml:train-shop` from ml/data/models/shop_traces/report.json; do not edit by hand. -->

Each request's trace as a **pattern**: its lines' keys, sorted (which lines it wrote and how many of each). The known-pattern lookup is deployed; LogBERT-lite is trained on the same patterns for comparison. Why: [ADR 0034](../adr/0034-shop-trace-model.md).

## Training

- **Baseline:** 2026-12-16T14:35:00+00:00 to 2026-12-17T14:25:00+00:00; held out from 2026-12-17T08:31:00+00:00 (the window model's split).
- **Traces:** 163,409 train, 52,610 held-out normal, 1 unusual (an error line), 504 skipped (next to a gap or the period's ends).
- **Known patterns:** 15, made of 32 keys. The held-out normal traces have 15 patterns. In time order instead, 1 of them would be a sequence never seen in training.
- **LogBERT-lite:** trained in 58 s on the CPU; alerts on a line never seen, or a surprise of 8.49 or more (just above every held-out normal trace).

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
| 1 | payments_crash | ended | 101 | 1 | 1 |
| 2 | db_outage | ended | 282 | 4 | 4 |
| 3 | slow_payments | stopped | 44 | 1 | 1 |
| 4 | db_outage | aborted | 145 | 5 | 5 |
| 5 | memory_leak | ended | 799 | 1 | 1 |
| 6 | memory_leak | ended | 991 | 1 | 1 |
| 7 | db_latency | ended | 398 | 28 | 28 |
| 8 | payments_crash | ended | 154 | **missed** | **missed** |
| 9 | payments_crash | ended | 140 | **missed** | **missed** |
| 10 | db_outage | ended | 170 | 10 | 10 |
| 11 | memory_leak | ended | 251 | **missed** | **missed** |
| 12 | slow_payments | stopped | 61 | 5 | 5 |
| 13 | db_outage | aborted | 79 | 5 | 5 |

| Model | Faults caught | Alarms outside faults |
| --- | --- | --- |
| Known patterns | 10 of 13 | 1 (10:04:17) |
| LogBERT-lite | 10 of 13 | 1 (10:04:17) |

Lines never seen in training in each fault's alerting traces (known patterns; the most common first). They show what each alert came from:

- **Fault 1** (payments_crash): `shop-orders | info | request completed | GET /orders/{order_id} 400`
- **Fault 2** (db_outage): `shop-orders | error | database error`, `shop-orders | error | request completed | POST /orders 503`, `shop-orders | info | request completed | GET /orders/{order_id} 400`
- **Fault 3** (slow_payments): `shop-orders | info | request completed | GET /orders/{order_id} 404`
- **Fault 4** (db_outage): `shop-orders | error | database error`, `shop-orders | error | request completed | GET /orders/{order_id} 503`, `shop-orders | error | request completed | POST /orders 503`
- **Fault 5** (memory_leak): `shop-storefront | info | request completed | POST /cart/:cartId/items 404`
- **Fault 6** (memory_leak): `shop-storefront | info | request completed | DELETE /cart/:cartId/items/:productId 404`
- **Fault 7** (db_latency): `shop-orders | error | database error`, `shop-orders | error | request completed | POST /orders 504`, `shop-storefront | error | checkout failed`
- **Fault 10** (db_outage): `shop-orders | error | database error`, `shop-orders | error | request completed | POST /orders 503`, `shop-storefront | error | checkout failed`
- **Fault 12** (slow_payments): `shop-orders | error | payment failed`, `shop-orders | error | request completed | POST /orders 504`, `shop-payments | info | request completed | POST /payments/authorize 499`
- **Fault 13** (db_outage): `shop-orders | error | database error`, `shop-orders | error | request completed | POST /orders 503`, `shop-storefront | error | checkout failed`
