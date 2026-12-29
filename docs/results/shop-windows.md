# The shop's window model

<!-- Written by `task ml:train-shop` from ml/data/models/shop_windows/report.json; do not edit by hand. -->

Each service's minutes, as a vector of line counts per key, error counts and request times, scored by a model trained on the normal baseline ([results](shop-baseline.md)). PCA residual is deployed; Isolation Forest is trained on the same minutes for comparison. Why, and how the threshold is set: [ADR 0033](../adr/0033-shop-window-model.md); request times and silence: [ADR 0095](../adr/0095-what-the-window-model-must-not-mind.md).

## Training

- **Baseline:** 2026-12-16T14:35:00+00:00 to 2026-12-17T14:25:00+00:00; the last 25 % is held out (from 2026-12-17T08:31:00+00:00).
- **Threshold:** just above the highest score of each service's held-out normal minutes, so held-out normal data never alerts, and at least 1: one spread away from normal.
- **Request times** count as varying by at least 5 ms, so a fraction of a millisecond cannot alert by itself.
- **Always alerts:** a minute without a line, in shop-orders, shop-payments, shop-storefront: no normal minute had one.
- **Always alerts:** a line never written in training, in shop-orders, shop-payments, shop-storefront: no normal minute had one.

| Service | Training minutes | Held-out normal | Unusual | Skipped | Keys | PCA components | Threshold, PCA | Threshold, Isolation Forest |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| shop-orders | 1,058 | 353 | 1 | 2 | 6 | 4 | 2.0005 | 0.7134 |
| shop-payments | 1,058 | 354 | 0 | 2 | 7 | 4 | 2.0297 | 0.7139 |
| shop-storefront | 1,058 | 353 | 1 | 2 | 19 | 10 | 4.2879 | 0.6249 |

_Unusual_: held-out minutes with an error line, which are not assumed normal. _Skipped_: minutes next to a gap in the run (cut short), or labelled with a fault.

| Unusual minute | Service | Errors | PCA | Isolation Forest |
| --- | --- | --- | --- | --- |
| 2026-12-17T10:42:00+00:00 | shop-orders | 2 | alert | no alert |
| 2026-12-17T10:42:00+00:00 | shop-storefront | 2 | alert | no alert |

## Made-up faults

Each service's held-out normal minutes, changed on purpose. The share of them that alert:

| Service | Change | PCA | Isolation Forest |
| --- | --- | --- | --- |
| shop-orders | every request 1 ms slower (nobody would notice: should not alert) | 0% | 0% |
| shop-orders | every request 500 ms slower | 100% | 50% |
| shop-orders | 5 more lines of an error never seen | 100% | 0% |
| shop-orders | silent: no lines at all | 100% | 0% |
| shop-orders | twice as many of every line | 20% | 16% |
| shop-orders | one more line, of a kind never seen | 100% | 0% |
| shop-payments | every request 1 ms slower (nobody would notice: should not alert) | 1% | 0% |
| shop-payments | every request 500 ms slower | 100% | 0% |
| shop-payments | 5 more lines of an error never seen | 100% | 0% |
| shop-payments | silent: no lines at all | 100% | 0% |
| shop-payments | twice as many of every line | 16% | 19% |
| shop-payments | one more line, of a kind never seen | 100% | 0% |
| shop-storefront | every request 1 ms slower (nobody would notice: should not alert) | 0% | 0% |
| shop-storefront | every request 500 ms slower | 100% | 10% |
| shop-storefront | 5 more lines of an error never seen | 100% | 0% |
| shop-storefront | silent: no lines at all | 100% | 0% |
| shop-storefront | twice as many of every line | 13% | 35% |
| shop-storefront | one more line, of a kind never seen | 100% | 0% |

## Real faults (the dev set)

The chaos checks of 2026-12-16, 09:47 to 10:49 UTC: 81 service-minutes, of which 15 overlap no fault. A fault is caught when a window labelled with it alerts, in any service. This set never sets a threshold; the evaluation is task 5.6's campaign.

| Fault | Scenario | Status | PCA alerted in | Isolation Forest alerted in |
| --- | --- | --- | --- | --- |
| 2 | db_outage | ended | shop-orders, shop-payments, shop-storefront | **missed** |
| 3 | slow_payments | stopped | **missed** | **missed** |
| 4 | db_outage | aborted | shop-orders, shop-storefront | **missed** |
| 5 | memory_leak | ended | shop-orders, shop-payments, shop-storefront | **missed** |
| 6 | memory_leak | ended | shop-orders, shop-storefront | **missed** |
| 7 | db_latency | ended | shop-orders, shop-storefront | shop-orders |
| 8 | payments_crash | ended | shop-orders, shop-payments, shop-storefront | **missed** |
| 9 | payments_crash | ended | shop-payments | **missed** |
| 10 | db_outage | ended | shop-orders, shop-storefront | **missed** |
| 11 | memory_leak | ended | **missed** | **missed** |
| 12 | slow_payments | stopped | shop-orders, shop-payments, shop-storefront | **missed** |
| 13 | db_outage | aborted | shop-orders, shop-storefront | **missed** |

| Model | Faults caught | Alarms outside faults |
| --- | --- | --- |
| PCA residual | 10 of 12 | 6 (shop-orders 09:47, shop-payments 09:47, shop-storefront 09:47, shop-orders 10:43, shop-payments 10:43, shop-storefront 10:43) |
| Isolation Forest | 1 of 12 | 0 |

## The deployed files

One ONNX file per service and `windows.json` (features, thresholds), in `ml/data/models/shop_windows/`. ONNX Runtime gives the same scores as the trained model on every baseline and dev minute:

| Service | Minutes compared | Largest relative difference | Alerts differing |
| --- | --- | --- | --- |
| shop-orders | 1,441 | 2.9e-16 | 0 |
| shop-payments | 1,441 | 2.9e-16 | 0 |
| shop-storefront | 1,441 | 4.3e-16 | 0 |
