# Chaos evaluation

<!-- Written by `task chaos:eval` from platform-db (ml/reports/chaos/); do not edit by hand. -->

Campaign 4 (seed 2568575514362185, ended): 24 faults on 2026-12-21, 17:08:37 to 20:44:52 UTC (3.6 h), each followed by a quiet gap. Every fault's symptoms are matched with the incidents the platform opened, in the lines' own time; a fault's span runs from its injection to 120 s after it was healed. How, and why: [ADR 0043](../adr/0043-chaos-evaluation.md).

## Summary

| Metric | Value | Target |
| --- | --- | --- |
| Incident recall | 23 of 24 faults: 96 % (95 % CI 80 to 99 %) | |
| Incident precision | 18 of 19 incidents: 95 % (95 % CI 75 to 99 %) | |
| False alarms per hour of normal traffic | 0.58 (1 in 1.7 h) | |
| Alerts in normal minutes | windows: shop-orders 0, shop-payments 0, shop-storefront 17 (of 104 minutes each); traces: 0 | |
| Time-to-detect, median | 35 s | ≤ 60 s: met |
| Time-to-detect, p90 | 90 s | |
| Time-to-detect, slowest | 138 s | |

Time-to-detect runs from the fault's injection (chaos-controller's clock) to the moment an incident took its first signal (the correlator's clock). Of that, the median wait for the signal's lines to end is 13 s (a minute must close, a request finish), and the median from there to the incident is 21 s (the detector's 15 s watermark, judging, Kafka).

## Per scenario

| Scenario | Faults | Detected | Median time-to-detect | Slowest | Incidents | First incident's severity |
| --- | --- | --- | --- | --- | --- | --- |
| db_latency | 4 | 4 | 38 s | 57 s | 4 | critical: 4 |
| db_outage | 4 | 4 | 25 s | 47 s | 4 | critical: 4 |
| error_spike | 4 | 3 | 35 s | 56 s | 3 | critical: 3 |
| memory_leak | 4 | 4 | 98 s | 138 s | 4 | minor: 3, critical: 1 |
| payments_crash | 4 | 4 | 30 s | 48 s | 4 | minor: 2, critical: 2 |
| slow_payments | 4 | 4 | 34 s | 69 s | 4 | critical: 4 |

_Incidents_: distinct incidents that took a signal of the scenario's faults. More than one per fault means the symptoms paused for 3 judged minutes and came back. _First incident's severity_: how severe the first incident of each fault ended up.

## Every fault

| Fault | Scenario | Target | Injected (UTC) | Healed | Time-to-detect | First signal | Incidents |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 15 | db_latency | orders-db | 17:18:19 | 17:20:19 | 24 s | trace: shop-storefront, shop-orders, shop-payments | `12f6d6ef` critical |
| 16 | memory_leak | shop-storefront | 17:29:40 | 17:31:40 | 96 s | window: shop-storefront | `cdaadd9a` minor |
| 17 | error_spike | shop-orders | 17:37:43 | 17:39:43 | **missed** | - | - |
| 18 | slow_payments | shop-payments | 17:45:46 | 17:47:46 | 69 s | trace: shop-storefront, shop-orders, shop-payments | `51c4aabe` critical |
| 19 | db_outage | orders-db | 17:54:14 | 17:55:14 | 23 s | trace: shop-storefront, shop-orders | `d2656796` critical |
| 20 | payments_crash | shop-payments | 18:03:29 | 18:04:29 | 48 s | window: shop-payments | `d130c0cd` critical |
| 21 | error_spike | shop-orders | 18:10:52 | 18:12:52 | 25 s | window: shop-storefront | `d130c0cd` critical |
| 22 | payments_crash | shop-payments | 18:17:55 | 18:18:55 | 21 s | window: shop-payments | `86a24812` minor |
| 23 | db_outage | orders-db | 18:25:23 | 18:26:23 | 25 s | trace: shop-storefront, shop-orders | `8be5566d` critical |
| 24 | slow_payments | shop-payments | 18:31:25 | 18:33:25 | 31 s | trace: shop-storefront, shop-orders, shop-payments | `8be5566d` critical |
| 25 | memory_leak | shop-storefront | 18:39:18 | 18:41:18 | 60 s | window: shop-storefront | `8f0e2de9` critical |
| 26 | db_latency | orders-db | 18:49:38 | 18:51:38 | 35 s | trace: shop-storefront, shop-orders | `8f0e2de9` critical |
| 27 | error_spike | shop-orders | 19:00:02 | 19:02:02 | 56 s | trace: shop-storefront, shop-orders | `aa0c3f90` critical |
| 28 | db_outage | orders-db | 19:07:04 | 19:08:04 | 24 s | trace: shop-storefront, shop-orders | `911b9e65` critical |
| 29 | db_latency | orders-db | 19:16:24 | 19:18:24 | 42 s | trace: shop-storefront, shop-orders | `a94b007b` critical |
| 30 | slow_payments | shop-payments | 19:28:09 | 19:30:09 | 35 s | trace: shop-storefront, shop-orders, shop-payments | `ec4f186f` critical |
| 31 | memory_leak | shop-storefront | 19:38:00 | 19:40:00 | 138 s | window: shop-storefront | `60778dc2` minor |
| 32 | payments_crash | shop-payments | 19:46:56 | 19:47:56 | 24 s | window: shop-payments | `60778dc2` minor |
| 33 | memory_leak | shop-storefront | 19:54:00 | 19:56:00 | 101 s | trace: shop-storefront | `6cd7ca5d` minor |
| 34 | db_outage | orders-db | 20:02:43 | 20:03:43 | 47 s | trace: shop-storefront, shop-orders | `b39e6de1` critical |
| 35 | error_spike | shop-orders | 20:09:12 | 20:11:12 | 35 s | trace: shop-storefront, shop-orders | `b0a4704f` critical |
| 36 | slow_payments | shop-payments | 20:20:17 | 20:22:17 | 33 s | trace: shop-storefront, shop-orders, shop-payments | `b0a4704f` critical |
| 37 | payments_crash | shop-payments | 20:27:41 | 20:28:41 | 36 s | window: shop-payments | `b4b5e538` critical |
| 38 | db_latency | orders-db | 20:37:15 | 20:39:15 | 57 s | trace: shop-storefront, shop-orders | `312c10e4` critical |

## False alarms

| Incident | Lines from (UTC) | Severity | Services | Minutes | Requests | Most frequent unseen key |
| --- | --- | --- | --- | --- | --- | --- |
| `e776e771` | 20:44:00 | minor | shop-storefront | 1 | 0 | - |

An incident is a false alarm only when it took no signal of any fault. An alert in a normal minute that joined an incident still open after a fault, or that opened one a fault's symptoms joined later, is not counted here. With faults a few minutes apart, most such alerts end up like that, so this count understates the noise. The summary's _Alerts in normal minutes_ counts every alert outside the faults' spans, whichever incident took it.

## How much was watched

The detector scored 216 of the campaign's 216 minutes (100 %); 104 of them meet no fault's span: the normal traffic false alarms are counted against. A minute it did not score (a stopped stack, a laptop asleep) counts as neither.
