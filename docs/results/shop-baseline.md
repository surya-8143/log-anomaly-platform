# The shop's normal baseline

This is the "normal" that the live models of task 5.3 learn from: 24 hours of the demo shop with simulated shoppers and no faults.

- How it was recorded: [the runbook](../runbooks/shop-baseline.md).
- What the files are and why: [ADR 0032](../adr/0032-shop-dataset-export.md).

The files themselves are not committed (`ml/data/processed/` is gitignored). This page records what they hold, so a model can be traced back to its data.

## The run

| What     | Value                                                                                                                                           |
| -------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| Period   | 2026-12-16 20:05 → 2026-12-17 19:55 IST (14:35 → 14:25 UTC): 1,430 minutes                                                                      |
| Stack    | `task up PROFILES=shop,pipeline`, started at 19:59:59 IST, without chaos                                                                        |
| Traffic  | k6, one squeezed day per hour (ADR 0019): 24 simulated days                                                                                     |
| Restarts | None                                                                                                                                            |
| Gaps     | 16 minutes, 12:48–13:03 IST on 2026-12-17: the battery ran down and Windows put the laptop to sleep. These minutes are left out of the windows. |
| Faults   | None: `chaos.faults` has no row in the period                                                                                                   |
| Export   | `task ml:export-shop -- --since 2026-12-16T20:05+05:30 --until 2026-12-17T19:55+05:30`                                                          |

## What it holds

| Table          | Rows                                                                                                                 |
| -------------- | -------------------------------------------------------------------------------------------------------------------- |
| Lines          | 340,389: storefront 271,264, payments 38,268, orders 30,857                                                          |
| Traces         | 216,524: 153,293 of 1 line, 55,591 of 2, 243 of 8 (a declined card), 7,397 of 10 (a purchase)                        |
| Windows        | 4,242: 1,414 minutes × 3 services                                                                                    |
| Silent windows | 2: orders and payments at 12:47 IST, the minute the laptop fell asleep, when only the storefront's lines got through |
| Keys           | 36                                                                                                                   |

Each service's minute:

| Service    | Lines a minute: median (lowest to highest) | Request time, median of each minute's p95    |
| ---------- | ------------------------------------------ | -------------------------------------------- |
| storefront | 211 (3 to 535)                             | 0.8 ms (most of its requests never leave it) |
| payments   | 26 (0 to 88)                               | 54.4 ms                                      |
| orders     | 21 (0 to 69)                               | 116.5 ms                                     |

## Things to know for task 5.3

- **One real failure, kept.** At 16:12:32 IST on 2026-12-17, orders' database did not answer within its 500 ms deadline (ADR 0015).
  - The order failed with a 504, and the checkout with a 502. The payment had already been captured.
  - That is 4 lines, and 4 keys seen exactly once.
  - No fault was running. It is part of the shop's normal life, so it stays in the baseline.
- **Every other key is common.** Each has at least 243 lines.
- **There are no start-up lines.** No service restarted inside the period, so every line belongs to a trace. Lines such as `orders starting` are keys the models will never have seen. A restart, a crash fault's or a deploy's, will therefore stand out.

## The keys

| Key                                                                                         | Lines  |
| ------------------------------------------------------------------------------------------- | ------ |
| `shop-storefront \| info \| request completed \| GET /products/:productId 200`              | 74,759 |
| `shop-storefront \| info \| request completed \| GET /products 200`                         | 38,862 |
| `shop-storefront \| info \| item added to cart`                                             | 34,648 |
| `shop-storefront \| info \| request completed \| POST /cart/:cartId/items 200`              | 34,648 |
| `shop-storefront \| info \| cart created`                                                   | 17,999 |
| `shop-storefront \| info \| request completed \| POST /cart 201`                            | 17,999 |
| `shop-storefront \| info \| request completed \| GET /cart/:cartId 200`                     | 12,506 |
| `shop-payments \| info \| request completed \| GET /healthz 200`                            | 8,194  |
| `shop-storefront \| info \| request completed \| GET /healthz 200`                          | 8,090  |
| `shop-orders \| info \| request completed \| GET /healthz 200`                              | 7,937  |
| `shop-orders \| info \| order created`                                                      | 7,640  |
| `shop-storefront \| info \| checkout started`                                               | 7,640  |
| `shop-payments \| info \| payment authorized`                                               | 7,397  |
| `shop-payments \| info \| payment captured`                                                 | 7,397  |
| `shop-payments \| info \| request completed \| POST /payments/authorize 201`                | 7,397  |
| `shop-payments \| info \| request completed \| POST /payments/{payment_id}/capture 200`     | 7,397  |
| `shop-orders \| info \| order paid`                                                         | 7,396  |
| `shop-orders \| info \| request completed \| POST /orders 201`                              | 7,396  |
| `shop-storefront \| info \| order placed`                                                   | 7,396  |
| `shop-storefront \| info \| request completed \| POST /checkout 201`                        | 7,396  |
| `shop-storefront \| info \| item removed from cart`                                         | 2,944  |
| `shop-storefront \| info \| request completed \| DELETE /cart/:cartId/items/:productId 200` | 2,944  |
| `shop-storefront \| info \| request completed \| POST /checkout 404`                        | 755    |
| `shop-storefront \| info \| request completed \| GET /cart/:cartId 404`                     | 749    |
| `shop-storefront \| info \| request completed \| GET /products/:productId 404`              | 742    |
| `shop-storefront \| info \| request completed \| POST /cart/:cartId/items 400`              | 699    |
| `shop-orders \| info \| request completed \| POST /orders 402`                              | 243    |
| `shop-orders \| warn \| payment declined`                                                   | 243    |
| `shop-payments \| info \| request completed \| POST /payments/authorize 402`                | 243    |
| `shop-payments \| warn \| payment declined`                                                 | 243    |
| `shop-storefront \| info \| request completed \| POST /checkout 402`                        | 243    |
| `shop-storefront \| warn \| payment declined`                                               | 243    |
| `shop-orders \| error \| database error`                                                    | 1      |
| `shop-orders \| error \| request completed \| POST /orders 504`                             | 1      |
| `shop-storefront \| error \| checkout failed`                                               | 1      |
| `shop-storefront \| error \| request completed \| POST /checkout 502`                       | 1      |

## The files

In `ml/data/processed/shop/baseline/`. The checksums let task 5.3 confirm it trains on this export.

| File              | Bytes      | SHA-256, first 16 characters |
| ----------------- | ---------- | ---------------------------- |
| `events.parquet`  | 12,878,754 | `169b38d83dd92d79`           |
| `traces.parquet`  | 6,397,379  | `9722e6a583541825`           |
| `windows.parquet` | 1,016,355  | `267f929e6d8381c6`           |
| `keys.parquet`    | 4,366      | `1b4b363873e7b4cf`           |
| `summary.json`    | 695        | `8212482f8e1005fd`           |
