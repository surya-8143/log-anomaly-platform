# The shop's window model

<!-- Written by `task ml:train-shop` from ml/data/models/shop_windows/report.json; do not edit by hand. -->

Each service's minutes, as a vector of line counts per key, error counts and request times, scored by a model trained on the normal baseline ([results](shop-baseline.md)). PCA residual is deployed; Isolation Forest is trained on the same minutes for comparison. Why, and how the threshold is set: [ADR 0033](../adr/0033-shop-window-model.md).

## Training

- **Baseline:** 2026-12-16T14:35:00+00:00 to 2026-12-17T14:25:00+00:00; the last 25 % is held out (from 2026-12-17T08:31:00+00:00).
- **Threshold:** just above the highest score of each service's held-out normal minutes, so held-out normal data never alerts.

| Service | Training minutes | Held-out normal | Unusual | Skipped | Keys | PCA components | Threshold, PCA | Threshold, Isolation Forest |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| shop-orders | 1,058 | 353 | 1 | 2 | 6 | 4 | 2.0005 | 0.7134 |
| shop-payments | 1,058 | 354 | 0 | 2 | 7 | 4 | 2.0297 | 0.7139 |
| shop-storefront | 1,058 | 353 | 1 | 2 | 19 | 10 | 4.3798 | 0.6249 |

_Unusual_: held-out minutes with an error line, which are not assumed normal. _Skipped_: minutes next to a gap in the run (cut short), or labelled with a fault.

| Unusual minute | Service | Errors | PCA | Isolation Forest |
| --- | --- | --- | --- | --- |
| 2026-12-17T10:42:00+00:00 | shop-orders | 2 | alert | no alert |
| 2026-12-17T10:42:00+00:00 | shop-storefront | 2 | alert | no alert |

## Made-up faults

Each service's held-out normal minutes, changed on purpose. The share of them that alert:

| Service | Change | PCA | Isolation Forest |
| --- | --- | --- | --- |
| shop-orders | every request 500 ms slower | 100% | 50% |
| shop-orders | 5 more lines of an error never seen | 100% | 0% |
| shop-orders | silent: no lines at all | 100% | 0% |
| shop-orders | twice as many of every line | 20% | 16% |
| shop-payments | every request 500 ms slower | 100% | 0% |
| shop-payments | 5 more lines of an error never seen | 100% | 0% |
| shop-payments | silent: no lines at all | 0% | 0% |
| shop-payments | twice as many of every line | 16% | 19% |
| shop-storefront | every request 500 ms slower | 100% | 10% |
| shop-storefront | 5 more lines of an error never seen | 100% | 0% |
| shop-storefront | silent: no lines at all | 100% | 0% |
| shop-storefront | twice as many of every line | 67% | 35% |

## Real faults (the dev set)

The chaos checks of 2026-12-16, 09:47 to 10:49 UTC: 81 service-minutes, of which 15 overlap no fault. A fault is caught when a window labelled with it alerts, in any service. This set never sets a threshold; the evaluation is task 5.6's campaign.

| Fault | Scenario | Status | PCA alerted in | Isolation Forest alerted in |
| --- | --- | --- | --- | --- |
| 2 | db_outage | ended | shop-orders, shop-payments, shop-storefront | **missed** |
| 3 | slow_payments | stopped | **missed** | **missed** |
| 4 | db_outage | aborted | shop-orders, shop-storefront | **missed** |
| 5 | memory_leak | ended | shop-payments, shop-storefront | **missed** |
| 6 | memory_leak | ended | shop-orders, shop-storefront | **missed** |
| 7 | db_latency | ended | shop-orders, shop-storefront | shop-orders |
| 8 | payments_crash | ended | shop-orders, shop-payments, shop-storefront | **missed** |
| 9 | payments_crash | ended | shop-payments | **missed** |
| 10 | db_outage | ended | shop-orders, shop-storefront | **missed** |
| 11 | memory_leak | ended | shop-storefront | **missed** |
| 12 | slow_payments | stopped | shop-orders, shop-payments, shop-storefront | **missed** |
| 13 | db_outage | aborted | shop-orders, shop-storefront | **missed** |

| Model | Faults caught | Alarms outside faults |
| --- | --- | --- |
| PCA residual | 11 of 12 | 6 (shop-orders 09:47, shop-payments 09:47, shop-storefront 09:47, shop-orders 10:43, shop-payments 10:43, shop-storefront 10:43) |
| Isolation Forest | 1 of 12 | 0 |

## The deployed files

One ONNX file per service and `windows.json` (features, thresholds), in `ml/data/models/shop_windows/`. ONNX Runtime gives the same scores as the trained model on every baseline and dev minute:

| Service | Minutes compared | Largest relative difference | Alerts differing |
| --- | --- | --- | --- |
| shop-orders | 1,441 | 2.2e-16 | 0 |
| shop-payments | 1,441 | 2.2e-16 | 0 |
| shop-storefront | 1,441 | 4.3e-16 | 0 |
