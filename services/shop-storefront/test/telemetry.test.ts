/** Traces and metrics (ADR 0017): one trace from the caller on to orders, trace IDs in
 * the log lines, and RED metrics at /metrics. */
import { SpanKind } from "@opentelemetry/api";
import {
  InMemorySpanExporter,
  SimpleSpanProcessor,
  TracerProvider,
} from "@opentelemetry/sdk-trace";
import { afterEach, describe, expect, it } from "vitest";

import { Metrics } from "../src/telemetry.ts";
import { fakeOrders, json, logLine, startShop, type FakeOrders, type Shop } from "./helpers.ts";

// A traceparent header as a caller (k6, later) sends it: version, trace, parent span, flags.
const CALLER_TRACE = "4bf92f3577b34da6a3ce929d0e0e4736";
const CALLER_SPAN = "00f067aa0ba902b7";
const TRACEPARENT = `00-${CALLER_TRACE}-${CALLER_SPAN}-01`;
const TRACEPARENT_FORMAT = /^00-([0-9a-f]{32})-([0-9a-f]{16})-01$/;

let shop: Shop | undefined;
let orders: FakeOrders | undefined;
afterEach(async () => {
  await shop?.close();
  await orders?.close();
  shop = undefined;
  orders = undefined;
});

/** The storefront with a fake shop-orders that places every order. */
async function start(tracerProvider?: TracerProvider): Promise<{ s: Shop; o: FakeOrders }> {
  orders = await fakeOrders((_body, response) =>
    json(response, 201, { order_id: "ord-1", status: "paid" }),
  );
  shop = await startShop({
    config: { ordersUrl: orders.url },
    ...(tracerProvider === undefined ? {} : { tracerProvider }),
  });
  return { s: shop, o: orders };
}

async function checkout(s: Shop, headers: Record<string, string> = {}): Promise<void> {
  const created = await s.http.post("/cart").set(headers).expect(201);
  const cartId = created.body.cart_id as string;
  await s.http.post(`/cart/${cartId}/items`).send({ product_id: "sku-1002", quantity: 1 });
  await s.http.post("/checkout").set(headers).send({ cart_id: cartId }).expect(201);
}

describe("traces", () => {
  it("continue the caller's trace and carry it on to orders", async () => {
    const { s, o } = await start();

    await checkout(s, { traceparent: TRACEPARENT, "x-request-id": "req-1" });

    const placed = await logLine(s.lines, { msg: "order placed" });
    const completed = await logLine(s.lines, { msg: "request completed", route: "/checkout" });
    expect(placed["trace_id"]).toBe(CALLER_TRACE);
    expect(completed["trace_id"]).toBe(CALLER_TRACE);
    expect(completed["span_id"]).toBe(placed["span_id"]);
    expect(completed["span_id"]).not.toBe(CALLER_SPAN); // the storefront's own span
    // orders gets the same trace, from the call's own client span.
    const sent = TRACEPARENT_FORMAT.exec(String(o.headers[0]?.["traceparent"]));
    expect(sent?.[1]).toBe(CALLER_TRACE);
    expect(sent?.[2]).not.toBe(completed["span_id"]);
  });

  it("start a new trace for each request that brings none", async () => {
    const { s } = await start();

    await s.http.get("/healthz").set("x-request-id", "first").expect(200);
    await s.http.get("/healthz").set({ "x-request-id": "second", traceparent: "00-bad-01" });

    const first = await logLine(s.lines, { msg: "request completed", request_id: "first" });
    const second = await logLine(s.lines, { msg: "request completed", request_id: "second" });
    expect(first["trace_id"]).toMatch(/^[0-9a-f]{32}$/);
    expect(second["trace_id"]).toMatch(/^[0-9a-f]{32}$/);
    expect(first["trace_id"]).not.toBe(second["trace_id"]);
  });

  it("are named after the route, with the call to orders as a child", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = new TracerProvider({
      spanProcessors: [new SimpleSpanProcessor({ exporter })],
    });
    const { s, o } = await start(provider);

    await checkout(s, { traceparent: TRACEPARENT });
    await s.http.get("/metrics").expect(200); // not traced
    await logLine(s.lines, { msg: "request completed", route: "/checkout" });

    const spans = exporter.getFinishedSpans();
    expect(spans.map((span) => span.name)).toEqual([
      "POST /cart",
      "POST /cart/:cartId/items",
      "POST", // the call to orders
      "POST /checkout",
    ]);
    const [, , call, server] = spans;
    expect(server?.kind).toBe(SpanKind.SERVER);
    expect(server?.parentSpanContext?.spanId).toBe(CALLER_SPAN);
    expect(server?.parentSpanContext?.isRemote).toBe(true);
    expect(call?.kind).toBe(SpanKind.CLIENT);
    expect(call?.parentSpanContext?.spanId).toBe(server?.spanContext().spanId);
    expect(o.headers[0]?.["traceparent"]).toBe(
      `00-${CALLER_TRACE}-${call?.spanContext().spanId}-01`,
    );
  });
});

describe("metrics", () => {
  it("count requests by method, route and status code", async () => {
    const { s } = await start();
    await checkout(s);
    await s.http.get("/cart/no-such-cart").expect(404);
    await s.http.get("/basket").expect(404);
    await logLine(s.lines, { msg: "request completed", route: null }); // counted before logged
    await s.http.get("/metrics").expect(200); // neither counted nor logged: the next one shows it

    const response = await s.http.get("/metrics").expect(200);

    expect(response.headers["content-type"]).toMatch(/^text\/plain/);
    const text = response.text;
    const histogram = "http_server_request_duration_seconds";
    for (const line of [
      `${histogram}_count{method="POST",route="/cart",status_code="201"} 1`,
      `${histogram}_count{method="POST",route="/checkout",status_code="201"} 1`,
      `${histogram}_count{method="GET",route="/cart/:cartId",status_code="404"} 1`,
      `${histogram}_count{method="GET",route="",status_code="404"} 1`,
      "process_resident_memory_bytes",
      "nodejs_eventloop_lag_seconds",
    ]) {
      expect(text).toContain(line);
    }
    expect(text).not.toContain('route="/metrics"');
    expect(s.lines().filter((line) => line["route"] === "/metrics")).toEqual([]);
  });

  it("count a method that is not standard as _OTHER", async () => {
    const metrics = new Metrics();

    metrics.observe("BREW", null, 404, 0.002);

    expect(await metrics.render()).toContain(
      'http_server_request_duration_seconds_count{method="_OTHER",route="",status_code="404"} 1',
    );
  });
});
