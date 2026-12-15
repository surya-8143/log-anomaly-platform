/**
 * Traces and metrics (ADR 0017).
 *
 * Traces: each request gets a server span, a child of the caller's span when the request
 * has a W3C `traceparent` header; otherwise the request starts a new trace. The call to
 * shop-orders gets a client span and sends its `traceparent`, so orders and payments carry
 * the same trace on. Spans are not exported yet. Their IDs go into the request's log lines
 * (`trace_id`, `span_id`), where the detector groups one request's lines across services.
 *
 * Node's automatic HTTP instrumentation must be loaded before Fastify and patches Node's
 * `http` module (`--import` hooks). Two Fastify hooks in `app.ts` do the same job in
 * plain sight, with the OpenTelemetry API and SDK.
 *
 * Metrics: `GET /metrics`, in the Prometheus text format. One histogram gives rate,
 * errors and duration (RED) per method, route and status code, with the same name, labels
 * and buckets in every shop service; process and Node.js runtime metrics come with it.
 */
import type { IncomingHttpHeaders } from "node:http";

import {
  ROOT_CONTEXT,
  defaultTextMapGetter,
  defaultTextMapSetter,
  type Context,
} from "@opentelemetry/api";
import { W3CTraceContextPropagator } from "@opentelemetry/core";
import { Histogram, Registry, collectDefaultMetrics } from "prom-client";

/** Prometheus scrapes here. Its requests are not logged, traced or counted: they are the
 * monitoring looking at the shop, not the shop's traffic. */
export const METRICS_PATH = "/metrics";

const propagator = new W3CTraceContextPropagator();

/** The caller's span, from a `traceparent` header; the root context without one. */
export function callerContext(headers: IncomingHttpHeaders): Context {
  return propagator.extract(ROOT_CONTEXT, headers, defaultTextMapGetter);
}

/** The headers that carry the span in `context` on to the next service: `traceparent`. */
export function traceHeaders(context: Context): Record<string, string> {
  const headers: Record<string, string> = {};
  propagator.inject(context, headers, defaultTextMapSetter);
  return headers;
}

/** 5 ms to 10 s, the same buckets in every shop service. */
const BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10];

/** Any other method is counted as `_OTHER`, so that made-up methods cannot create new
 * time series (the name OpenTelemetry uses for the same purpose). */
const STANDARD_METHODS = new Set([
  "GET",
  "HEAD",
  "POST",
  "PUT",
  "PATCH",
  "DELETE",
  "OPTIONS",
  "CONNECT",
  "TRACE",
]);

/** The service's Prometheus registry. */
export class Metrics {
  readonly registry = new Registry();
  readonly #duration: Histogram<"method" | "route" | "status_code">;

  constructor() {
    this.#duration = new Histogram({
      name: "http_server_request_duration_seconds",
      help: "Time to answer a request, by method, route and status code.",
      labelNames: ["method", "route", "status_code"],
      buckets: BUCKETS,
      registers: [this.registry],
    });
    collectDefaultMetrics({ register: this.registry }); // memory, CPU, event loop, GC
  }

  /** Counts one answered request. `route` is null when no route matched. */
  observe(method: string, route: string | null, status: number, seconds: number): void {
    this.#duration.observe(
      {
        method: STANDARD_METHODS.has(method) ? method : "_OTHER",
        route: route ?? "",
        status_code: String(status),
      },
      seconds,
    );
  }

  get contentType(): string {
    return this.registry.contentType;
  }

  render(): Promise<string> {
    return this.registry.metrics();
  }
}
