# 17. Shop traces and metrics: one trace_id across services, RED metrics at /metrics

- **Status:** Accepted
- **Date:** 2026-12-15

## Context

One checkout passes through three services: storefront → orders → payments. Until now, each service gave it its own `request_id`, so nothing in the logs said that the lines of the three services belonged to the same customer action.

- **The sequence model needs it (Phase 5).** It reads the template sequence of one request across all services. That needs one ID shared by every line of the request, in every service.
- **The plan (task 3.4)** asks for OpenTelemetry in all three services: trace context passed between them, `trace_id` and `span_id` in the logs, and Prometheus RED metrics (rate, errors, duration) at `/metrics`.
- **There is no trace backend yet.** Jaeger or Tempo is a stretch idea. The IDs only need to reach the logs now.
- **Constraints:** $0, 16 GB RAM, a Windows laptop. The storefront runs its TypeScript files directly on Node 24 (ADR 0014).

## Decision

### Trace context: W3C, through OpenTelemetry

- **Each request gets a server span.** If the request has a `traceparent` header, the span is a child of the caller's span, in the caller's trace. Otherwise the request starts a new trace (a random 32-hex-digit `trace_id`). A header that is not valid also starts a new trace.
- **Each call to another service gets a client span**, and sends a `traceparent` made from it. orders' server span is a child of the storefront's client span, and so on.
- **Every span is kept** (sampling "parent-based, always on"). Spans are **not exported**: there is no exporter, so they end in memory. Adding a trace backend later means adding an exporter and its address; the IDs in the logs stay the same.
- **The storefront accepts a caller's `traceparent`.** k6 (task 3.6) can then tie the requests of one user journey together.

| Service    | How                                                                                                                                                                    |
| ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| storefront | Two Fastify hooks with the OpenTelemetry API and SDK (`@opentelemetry/sdk-trace` 3.x): the first starts the span, the last ends it. `orders.ts` makes the client span. |
| orders     | OpenTelemetry's FastAPI instrumentation on the app, and its httpx instrumentation on the payments client. Both are applied explicitly, to one app and one client.      |
| payments   | `otelhttp.NewHandler` around the router, with `otelhttp.RouteMiddleware` to name the span after the matched route.                                                     |

Spans are named after the route pattern: `POST /checkout`, `POST /orders`, `POST /payments/{payment_id}/capture`.

### Logs: trace_id and span_id on the lines of a request

**Every line written while handling a request** carries `trace_id` and `span_id`: the same rule as `request_id` (ADR 0014). Lines outside any request (`orders started`, `payments stopping`) have neither: they belong to no trace.

One checkout on the laptop, shortened:

```
storefront  {"msg":"order placed",       "trace_id":"b6daca90…","span_id":"87732f06…"}
orders      {"msg":"order paid",         "trace_id":"b6daca90…","span_id":"ad875926…"}
payments    {"msg":"payment authorized", "trace_id":"b6daca90…","span_id":"91474644…"}
payments    {"msg":"payment captured",   "trace_id":"b6daca90…","span_id":"00e11162…"}
```

- **storefront and payments** bind the IDs into the request's logger, as they already bind `request_id`.
- **orders** adds them in `py_common.logs`, from the span in progress. The platform's own Python services will get them the same way.
- **`request_id` stays.** It names one request inside one service, and a caller can choose it (`x-request-id`).

### Metrics: one histogram, the same in every service

`GET /metrics`, in the Prometheus text format, through each language's official Prometheus client: `prom-client`, `prometheus-client`, `client_golang`.

```
http_server_request_duration_seconds{method, route, status_code}   histogram, seconds
```

| RED          | PromQL (per service, by the `job` label Prometheus adds)                                               |
| ------------ | ------------------------------------------------------------------------------------------------------ |
| **R**ate     | `sum by (route) (rate(http_server_request_duration_seconds_count[1m]))`                                |
| **E**rrors   | the same with `{status_code=~"5.."}`, divided by the rate                                              |
| **D**uration | `histogram_quantile(0.95, sum by (le, route) (rate(http_server_request_duration_seconds_bucket[5m])))` |

- **It is recorded by the code that writes `request completed`**, so a metric and its log line never disagree.
- **Labels stay few.** `route` is the pattern, not the URL, and is empty when no route matched. A method that is not standard counts as `_OTHER`, OpenTelemetry's name for the same thing. A made-up URL or method cannot add new time series.
- **The same buckets everywhere:** 5 ms to 10 s (0.005 … 10). Python's default has extra buckets, so they are set explicitly.
- **Process and runtime metrics come with it:** memory, CPU, garbage collection; event-loop lag in Node. The "leak memory" fault (task 3.5) shows up in `process_resident_memory_bytes`.
- **Scrapes of `/metrics` are not logged, traced or counted.** They are the monitoring looking at the shop, not the shop's traffic.

### A fix found on the way

orders wrote httpx's own lines, such as `HTTP Request: POST http://…/payments/pay_OGTF…/capture "HTTP/1.1 200 OK"`. These have values inside `msg`, against ADR 0014: Drain3 would see a new template for every payment. The `httpx` logger is now set to warnings only, like uvicorn's and Alembic's, and a test checks it.

## Consequences

- **Phase 3's "done when" is met on the laptop:** one checkout shows the same `trace_id` in all three services' logs.
- **The detector can group a request's lines by `trace_id`** (Phase 5). Lines without a trace (start, stop) only go to the per-service window model.
- **All of one service's lines for a request share its server span's ID.** orders' calls to payments have their own client spans, but orders writes no lines inside them.
- **A request the client abandons** before the storefront answers may leave its span unended. With no exporter, nothing is lost.
- **On Windows, orders shows no process metrics.** Python's process collector reads Linux's `/proc`; the containers have them.
- **Counters live in memory** and start again from zero when a service restarts. Prometheus' `rate()` handles that.
- **`/healthz` requests are logged and counted**, like any request. If Compose healthchecks (task 3.7) make them too many, that is decided there.

## Alternatives considered

- **Node's automatic instrumentation** (`@opentelemetry/instrumentation-http`, or `auto-instrumentations-node`, which has 49 direct dependencies): it must be loaded with `--import` before Fastify, and patches Node's `http` module. That is fragile with Node running `.ts` files directly, and it hides where spans begin. Two hooks show it in plain sight.
- **`@fastify/otel`**, the Fastify plugin: it brings `@opentelemetry/instrumentation`, with its module-patching hooks, as a dependency, for what two hooks do.
- **Reading the active span in a pino mixin or a slog handler:** in Node, that needs a context manager carrying the span through every `await`. Binding the IDs into the request's logger is the mechanism `request_id` already uses.
- **OpenTelemetry metrics with a Prometheus exporter:** the exporter is a beta in Python (0.67b1) and pre-1.0 in Node (0.302.0), and it adds a translation layer. The Prometheus clients are Prometheus' own and stable.
- **A placeholder `trace_id` (null, or zeros) on lines outside a request:** it looks like data, and zeros would group unrelated lines into one "trace". The ingestor's contract (task 4.4) treats a missing field as null anyway.
- **A separate port for `/metrics`:** one port per service is simpler for Compose and Kubernetes; scrapes are already kept out of the logs and traces.
