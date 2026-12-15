# 15. shop-orders: save the order, pay for it, and stay quick when the database is not

- **Status:** Accepted
- **Date:** 2026-12-15

## Context

The storefront's checkout sends the cart to `POST {ORDERS_URL}/orders` (ADR 0014). Task 3.2 builds the service behind that address.

- It must keep orders, so they survive a restart. That means a database.
- It takes the payment through shop-payments (task 3.3, Go), so the shop has a chain of three calls: storefront → orders → payments.
- It reaches its database **through Toxiproxy**. Later tasks inject database faults (latency, a cut connection) there, without touching Postgres. The anomaly models must then see those faults in the logs.

Constraints:

- **$0, 16 GB RAM:** the Postgres and Toxiproxy containers are capped at 256 MB and 64 MB.
- **Windows host:** commands run through Task. Other projects on this laptop already use ports 3000 and 8001.
- **One log format** for every service (ADR 0014). This is the first Python service, so the shared logging code is written now.

## Decision

### The service

**FastAPI on uvicorn, SQLAlchemy 2 (async) with the psycopg 3 driver, Alembic for migrations.**

- **API:**
  - `POST /orders` creates and pays for an order.
  - `GET /orders/{order_id}` returns one.
  - `GET /healthz` says the process is up. `GET /readyz` says the database answers too.
- **Data:**
  - Two tables, `orders` and `order_items`.
  - IDs are UUIDs. Money is whole cents plus a currency.
  - A check constraint allows only the four statuses: `pending`, `paid`, `payment_declined`, `payment_failed`.
- **Migrations:**
  - Alembic scripts in `shop_orders/migrations/versions/` create and change the tables. The schema has a history in git.
  - `shop-orders migrate` applies them as a separate step before `shop-orders serve`. It does not run on every start: with several copies of the service (Kubernetes, later), they would race to migrate.
  - A test checks that the migrations and the model classes describe the same tables.
- **Validation:** the order is refused with 400 `invalid_request` when:
  - its items do not add up to `total_cents`;
  - a product appears twice;
  - a number arrives as text (`"2"`).

### The order's way through

1. **Save it as `pending`.** It is saved first, so a payment never exists without an order.
2. **Authorize** the amount with shop-payments.
3. **Capture** it.
4. **Mark it `paid`.**

| What happened                              | Order status       | Answer | Code                                       |
| ------------------------------------------ | ------------------ | ------ | ------------------------------------------ |
| Paid                                       | `paid`             | 201    | (the order)                                |
| shop-payments declined the card (402)      | `payment_declined` | 402    | `payment_declined`                         |
| shop-payments did not answer in time       | `payment_failed`   | 504    | `payments_timeout`                         |
| No connection, an error status, a bad body | `payment_failed`   | 502    | `payments_unreachable`, `_error_status`, … |
| The database is down                       | (not saved)        | 503    | `database_unavailable`                     |
| The database is too slow                   | (not saved)        | 504    | `database_timeout`                         |

A decline is not a failure of the shop. It is logged at `warn`. The storefront answers the customer 402 `payment_declined` and keeps the cart.

### The contract with shop-payments (built in task 3.3)

```
POST /payments/authorize              {"order_id", "amount_cents", "currency"}
     201 {"payment_id", "status": "authorized"}
     402 {"error": "<why>", "message"}               the card was declined
POST /payments/{payment_id}/capture
     200 {"payment_id", "status": "captured"}
```

It is defined in `shop_orders/payments.py` until the contracts move to `contracts/` (task 4.4).

### Deadlines, from the customer inwards

| Call                | Deadline               | Setting               |
| ------------------- | ---------------------- | --------------------- |
| storefront → orders | 2,000 ms               | `ORDERS_TIMEOUT_MS`   |
| orders → database   | 500 ms per transaction | `DB_TIMEOUT_MS`       |
| orders → payments   | 500 ms per call        | `PAYMENTS_TIMEOUT_MS` |

An order takes two transactions and two payment calls: at most 2,000 ms, the storefront's own deadline. **Each deadline covers the whole exchange.** It is an `asyncio.timeout` around the transaction or the HTTP call, not a per-socket timeout.

Postgres' own `statement_timeout` would not do this. It only counts time inside the server, so latency that Toxiproxy adds on the network is invisible to it.

### When the database misbehaves

- A transaction past its deadline is cancelled and answers **504 `database_timeout`**.
- A refused, reset or closed connection answers **503 `database_unavailable`**.
- Both write a `database error` line with the reason. A test checks that the answer comes within the deadline, not after the database's delay.
- **Pooled connections are tested before use** (`pool_pre_ping`). After a cut, the next request opens a fresh connection; a test checks the service recovers.
- **A timed-out request gives its connection back.** A test sends more timeouts than there are pooled connections, then checks the next order still succeeds.
- Other database errors, such as a broken constraint or a driver used the wrong way, are bugs. They answer 500 `internal`.

### Logs

`py_common.logs` (in `libs/py-common`) writes ADR 0014's line from Python, with structlog. It is used by orders now and by the platform's own Python services later.

- Lines from libraries that use Python's `logging` module (uvicorn, Alembic, SQLAlchemy) get the same shape, plus a `logger` field.
- uvicorn's and Alembic's informational lines put values inside the text ("Uvicorn running on …"). They are turned off and replaced by fixed ones: `orders started` with an `address` field, `database migrated` with a `revision` field.

### On the laptop

- **Ports:** storefront 8100, orders 8101, payments 8102. `task shop:storefront` and `task shop:orders` run them.
- `task up PROFILES=shop` starts `orders-db` and `toxiproxy`.
  - The database has no published port. The laptop reaches it through Toxiproxy at 127.0.0.1:5433.
  - Toxiproxy's API is at 127.0.0.1:8474.
- **Windows needs the "selector" event loop.** psycopg's async mode does not work with Windows' default ("proactor") loop, which uvicorn would pick there. The server sets `loop="asyncio:SelectorEventLoop"`, which is also Linux's default.

### Tests

- **A real database:** Testcontainers starts Postgres 17 and Toxiproxy in throwaway containers, once per test run, and migrates the tables. Every test reaches the database through Toxiproxy, as the service does in Compose.
- **A real server:** the app runs on real uvicorn, built by the same function as production, on a free port in a background thread. A fake shop-payments answers inside the process (`httpx.MockTransport`).
- **Without Docker,** these tests are skipped on the laptop, with a message saying to start Docker Desktop. In CI (where `CI` is set) they fail instead, so they cannot be skipped by accident where they count.

## Consequences

- **The models will see database faults the way users feel them:**
  - `database error` lines and quick 503 or 504 answers in orders;
  - `checkout failed` lines with `upstream_status` 503 or 504 in the storefront.

  Neither service hangs.

- **The failure stays visible in the data.** The order is saved before payment, so an order whose payment failed stays in the table as `payment_failed`.
  - A crash between saving and paying leaves a `pending` order. A real shop would reconcile those with a background job; this one does not.
- **No idempotency yet.** If the customer retries after a failure, a second order is created, and the first stays `payment_failed`. A real shop would send an `Idempotency-Key`. This is left out on purpose and recorded here.
- **Capture follows authorization immediately.** A real shop captures at shipping. This keeps the demo to one request with a three-service trace.
- **On Windows, "payments is not running" shows up as `timeout`, not `unreachable`.** Windows takes about 2 s to report a refused local connection, longer than the 500 ms deadline. On Linux (containers, CI) the refusal is immediate.
- **`request_id` is per service.** One checkout gets one ID in the storefront and another in orders; for now they are linked by `cart_id`. In task 3.4, `trace_id` links them.

## Alternatives considered

- **Plain (non-async) SQLAlchemy, run in threads:** a query stuck behind Toxiproxy cannot be cancelled from outside, so a client-side deadline cannot be enforced.
- **The asyncpg driver:** it works with Windows' default event loop. But Alembic would need a second, non-async driver; psycopg 3 does both.
- **Creating the tables at startup** (`metadata.create_all`): there is no history, and a table cannot be changed later without losing data.
- **Calling payments before saving the order:** if the save then failed, money would be taken for an order the shop does not know about.
- **Starlette's `TestClient` for the API tests:** it is moving to a new package (`httpx2`). A real uvicorn server also tests the real server setup, including the Windows event loop that `TestClient` would have hidden.
- **SQLite for the tests:** it is a different database. A real Postgres in a container catches what SQLite would not: UUID columns, check constraints, connection failures.
