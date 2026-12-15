# 14. The shop's storefront, and one log line format for every shop service

- **Status:** Accepted
- **Date:** 2026-12-15

## Context

Phase 3 builds the demo shop: the system the platform watches. Phases 1 and 2 trained models on HDFS logs. From phase 4 on, the pipeline reads the shop's own logs:

1. Drain3 turns each line's message into a template.
2. Lines are grouped into sessions.
3. The models score each session's sequence of templates.

The shop has three services in three languages: the storefront (Node), orders (Python, task 3.2) and payments (Go, task 3.3). Their logs must be readable by one parser, without rules for each service. The storefront is written first, so it sets the format.

The storefront is the shop's front door: products, cart and checkout. Checkout calls orders, and from task 3.2 orders calls payments. A fault in payments should therefore show up upstream, in the storefront's logs too. That chain of calls is what makes the shop worth monitoring.

Constraints:

- **$0 and 16 GB RAM:** the storefront must be small. No database of its own.
- **Windows host:** commands run through Task.
- **Node 24 LTS** is installed with nvm (`.nvmrc`).

## Decision

### The storefront

**Fastify 5 on Node 24, in TypeScript.**

- **Running it:**
  - `npm run dev` runs `src/server.ts` directly; Node 24 drops the types and runs the rest.
  - `tsc` checks the types (`task lint`) and compiles to `dist/` for the container image (task 3.7).
- **API:**
  - `GET /products`, `GET /products/:productId`
  - `POST /cart`, `GET /cart/:cartId`
  - `POST /cart/:cartId/items`, `DELETE /cart/:cartId/items/:productId`
  - `POST /checkout`
  - `GET /healthz`
- **Data:**
  - JSON fields are snake_case.
  - Money is whole cents plus a currency: `"price_cents": 8999, "currency": "EUR"`. Fractions never appear.
  - Errors answer `{"error": "<code>", "message": "<text>"}`. The code (such as `cart_not_found`) is stable, so a test or a client can rely on it.
  - Request bodies are checked against JSON Schemas; an invalid body answers 400.
- **Carts:**
  - Carts are kept in memory, with at most `MAX_CARTS` of them (10,000).
  - Past that, the least recently used cart is dropped. Traffic creates carts that are never checked out, and memory must not grow forever.
  - Orders, which must survive a restart, belong to shop-orders.
- **Checkout:**
  - Checkout makes one call, `POST {ORDERS_URL}/orders`, with a deadline (`ORDERS_TIMEOUT_MS`, 2 s).
  - When it succeeds, the cart is deleted and the answer is 201 with the order ID.
  - When it fails, the cart is kept so the customer can retry, and the answer says why. Codes:

    | What happened                                      | Answer | Code                  |
    | -------------------------------------------------- | ------ | --------------------- |
    | No answer from orders within the deadline          | 504    | `orders_timeout`      |
    | No connection to orders                            | 502    | `orders_unreachable`  |
    | Orders answered with an error status (non-2xx)     | 502    | `orders_error_status` |
    | Orders answered 2xx without an order ID and status | 502    | `orders_bad_response` |

  - The request and answer shapes are defined in `src/orders.ts` until they move to `contracts/` in task 4.4.

### The log line, for every shop service

Each service writes one JSON object per line, on stdout:

```json
{
  "level": "error",
  "time": "2026-12-15T09:11:55.463Z",
  "service": "shop-storefront",
  "request_id": "7b3f33e6-…",
  "cart_id": "9c901152-…",
  "reason": "unreachable",
  "duration_ms": 31.89,
  "msg": "checkout failed"
}
```

| Field                 | Rule                                                                                                |
| --------------------- | --------------------------------------------------------------------------------------------------- |
| `time`                | ISO 8601, UTC, milliseconds.                                                                        |
| `level`               | A lowercase name: `debug`, `info`, `warn`, `error`, `fatal`. Never a number (pino's default is 30). |
| `service`             | The service's name, on every line.                                                                  |
| `msg`                 | **Fixed text for each kind of event.** Values never go inside it.                                   |
| other fields          | The values that change, in snake_case (`cart_id`, `status_code`, `duration_ms`).                    |
| `request_id`          | On every line written while handling a request. Kept from the caller's `x-request-id` header.       |
| `trace_id`, `span_id` | Added by OpenTelemetry in task 3.4.                                                                 |
| `err`                 | An error, as an object with `type`, `message` and `stack`.                                          |

- **One flat line per request.** It has the message `request completed`, with `method`, `route`, `status_code` and `duration_ms`.
  - `route` is the pattern (`/cart/:cartId`), not the URL, so a million cart IDs stay one route.
  - A 5xx answer logs at `error`. A 4xx is the client's mistake and logs at `info`.
- **No `pid` or `hostname`.** In Docker and Kubernetes, the container's labels already say where a line came from.

Each service sets up its own logging library to write this shape:

- pino in the storefront;
- structlog in orders (task 3.2);
- slog in payments (task 3.3; slog writes `INFO` by default, so it is set up to write `info`).

The ingestor (phase 4) does not translate between formats.

## Consequences

- **Templates are events.** Because `msg` never holds a value, Drain3 needs no masking for these logs. `"checkout failed"` is one template, whatever the cart or the reason.
  - With values in the text, every missed mask would make a new template. A new template looks like an anomaly to the models.
  - The values stay searchable as fields.
- **`request_id` links one request's lines** until tracing exists. From task 3.4, `trace_id` also links them across services.
- **A failure in orders is visible in the storefront's own logs:** a `checkout failed` line with a `reason`, and a 502 or 504. That is what the models will learn to notice.
- **Carts are lost when the storefront restarts.** That is accepted for a demo shop. A crash fault (task 3.5) will even show it as a realistic symptom.
- **Node 24 is required.** `engines` and `.nvmrc` say so; CI runs Node 24.
  - Node can only drop types that leave plain JavaScript behind. So `enum`, `namespace` and constructor parameter properties are not allowed; `erasableSyntaxOnly` in `tsconfig.json` reports them.
  - Node does not check types; `tsc` in `task lint` does.
- **Fastify's own log lines** (such as "server listening") are shaped by a custom `LogController` in `src/app.ts`, so they follow the format too.

## Alternatives considered

- **Express:** it has no built-in JSON Schema validation and no built-in structured logger. Fastify has both (pino is part of it), and it is faster.
- **Running TypeScript with tsx or ts-node:** that is one more tool to install and keep up to date. Node 24 runs `.ts` files itself.
- **Fastify's default request logs:** two lines per request ("incoming request", "request completed"), with nested `req` and `res` objects. One flat line has the same facts, is half the volume and is easier to parse.
- **Keeping carts in Redis or Postgres:** that is another container and more RAM for data the project does not study. Orders are stored in Postgres (task 3.2).
- **Plain text or logfmt:** JSON is parsed without a regex by the OpenTelemetry Collector, the ingestor and `jq`, in every language.
- **Values inside the message, printf style** (`"cart 9c90… created"`): it reads well for people, but the parser must guess which words are values, and every wrong guess is a false anomaly.
