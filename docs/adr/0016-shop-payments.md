# 16. shop-payments: a simulated card processor with realistic noise

- **Status:** Accepted
- **Date:** 2026-12-15

## Context

shop-orders authorizes and captures every order through shop-payments (ADR 0015 fixed the contract). Task 3.3 builds that service in Go, the shop's third language.

- **No real payments.** The shop is a demo, and the project's rules forbid handling card details. The service must only pretend.
- **The logs are training and test data.** The anomaly models learn what a normal day looks like. A day where every payment succeeds instantly is not normal, so they would flag ordinary declines as incidents.
- **Later tasks inject faults here** (task 3.5: slowness, errors). The service needs a delay and error paths that can be pushed.
- **One log format** (ADR 0014), now from Go's `log/slog`.

## Decision

### The service

**Go standard library only:** `net/http` routing with methods and `{payment_id}` patterns, `log/slog` for JSON logs, `crypto/rand` for IDs. No framework, no third-party modules.

```
POST /payments/authorize              {"order_id", "amount_cents", "currency"}
     201 {"payment_id", "order_id", "amount_cents", "currency", "status": "authorized"}
     402 {"error": "card_declined" | "amount_limit", "message"}
     400 {"error": "invalid_request", "message"}
POST /payments/{payment_id}/capture
     200 {..., "status": "captured"}
     404 {"error": "payment_not_found", "message"}
GET  /payments/{payment_id}           200 the payment, or 404
GET  /healthz                         200 {"status": "ok"}
```

- **No card data at all.** The request carries an order ID and an amount. Payment IDs are `pay_` plus 26 random characters.
- **Validation as strict as orders':** an amount sent as text (`"6993"`) or with a fraction (`69.93`) is refused with 400, not converted. So is a body with a second JSON object after the first.

### The simulation

| What            | Default                  | Setting               | Why                                                                 |
| --------------- | ------------------------ | --------------------- | ------------------------------------------------------------------- |
| Random declines | 3% of authorizations     | `DECLINE_RATE`        | Real shops see a few percent. Declines are normal, not an incident. |
| Amount limit    | above €1,000 is declined | `MAX_AMOUNT_CENTS`    | A second, rarer decline reason, with its own `code` in the log.     |
| Processing time | 40 ms, ±50% (20–60 ms)   | `PROCESSING_DELAY_MS` | Durations vary, as a card network's do. Task 3.5 can raise it.      |
| Payments kept   | 100,000, oldest dropped  | `MAX_PAYMENTS`        | Memory stays bounded however long the load test runs.               |

- The storefront allows up to 10 of each product, so a cart can reach about €4,600. Only unusually big carts hit the limit.
- The random source is passed into the server. Tests give it a fixed number, so a decline or an approval is chosen, not hoped for.

### Capture

- **Capture is idempotent.** Capturing a payment twice answers 200 both times and logs `payment already captured` the second time. A caller that retries after a lost answer is not punished.
- **An unknown payment** answers 404 `payment_not_found`.

### When the caller gives up

orders waits at most 500 ms per call (ADR 0015). If it hangs up during the processing time, shop-payments:

- stops at once and keeps no payment;
- logs `caller gave up` at `warn`, with the step (`authorize` or `capture`);
- logs the request with **status 499** (nginx's "client closed request"). Nothing is sent, as nobody is listening.

### Logs

The same line as ADR 0014, written by `slog.JSONHandler` with a small `ReplaceAttr` function:

- **Time:** UTC with milliseconds, `2026-12-15T10:31:02.123Z`.
- **Levels:** `debug`, `info`, `warn`, `error`, `fatal`. Go has no fatal level; `fatal` is level 12 here, used for "the service cannot start".
- **One `request completed` line per request**, with `route` as the pattern (`/payments/{payment_id}/capture`), so payment IDs do not create a new route each.
- **Errors** are an `err` object `{type, message}`; a panic adds `stack`. A panic answers 500 `internal`, and the service keeps running.
- `slog` writes `time`, `level` and `msg` first, then the other fields. The order differs from the Node and Python services, which does not matter in JSON.

### On the laptop

`task shop:payments` runs it on http://127.0.0.1:8102, the address orders uses by default.

## Consequences

- **Normal logs carry normal noise:** about 3 `payment declined` warnings per 100 orders, and durations that vary. The models must learn that this is fine, and flag only a change from it.
- **Payments live in memory.** A restart loses them. An order authorized just before a restart and captured just after gets 404, which orders reports as `payments_error_status`. This is rare, visible in both services' logs, and accepted for a demo.
- **Copies of the service would not share payments.** If Kubernetes ran two, a capture could reach the copy that did not authorize it. The service stays at one copy until it has a database, if ever.
- **No authorization expiry or refunds.** A real processor voids an authorization that is never captured. Here capture follows at once (ADR 0015), so nothing waits to expire.

## Alternatives considered

- **A web framework (Gin, Echo, chi):** since Go 1.22 the standard router matches methods and path values, which is all this service needs. No module to download or update.
- **zerolog or zap for logging:** faster, but `log/slog` is in the standard library and fast enough for a demo shop.
- **A database for payments:** more realistic, but a second database to run and fault. orders already shows database faults (ADR 0015).
- **Declining a fixed share in order (every 33rd payment):** the pattern would be regular, and a sequence model such as DeepLog could learn the period. Random declines are not predictable.
- **No processing delay:** every payment would take under a millisecond, and a slow-payments fault would stand out against an unrealistic baseline.
