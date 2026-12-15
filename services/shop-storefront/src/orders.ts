/**
 * The call from checkout to shop-orders (task 3.2): `POST {ORDERS_URL}/orders`.
 *
 * This file defines the request and answer until the shop's API contract moves to
 * `contracts/` (task 4.4). Every failure becomes an `OrdersError` with a reason, so
 * checkout can answer 502 or 504 and log why (ADR 0014). The call has its own client span
 * and sends its `traceparent`, so orders continues the checkout's trace (ADR 0017).
 */
import { SpanKind, SpanStatusCode, trace, type Context, type Tracer } from "@opentelemetry/api";

import { traceHeaders } from "./telemetry.ts";

export interface OrderLine {
  readonly product_id: string;
  readonly quantity: number;
  readonly unit_price_cents: number;
}

export interface OrderRequest {
  readonly cart_id: string;
  readonly items: readonly OrderLine[];
  readonly total_cents: number;
  readonly currency: string;
}

export interface OrderCreated {
  readonly order_id: string;
  readonly status: string;
}

/** timeout: no answer in time; unreachable: no connection; error_status: a non-2xx answer;
 * bad_response: a 2xx answer without an order ID and status; payment_declined: orders
 * answered 402, the customer's card was declined (not a failure of the shop). */
export type OrdersFailure =
  "timeout" | "unreachable" | "error_status" | "bad_response" | "payment_declined";

export class OrdersError extends Error {
  readonly reason: OrdersFailure;
  readonly status: number | undefined;

  constructor(reason: OrdersFailure, message: string, status?: number) {
    super(message);
    this.name = "OrdersError";
    this.reason = reason;
    this.status = status;
  }
}

export interface OrdersClient {
  /** `context` holds the checkout's span, the parent of the call's own span. */
  createOrder(order: OrderRequest, context: Context): Promise<OrderCreated>;
}

export function httpOrdersClient(baseUrl: string, timeoutMs: number, tracer: Tracer): OrdersClient {
  return {
    async createOrder(order, context) {
      const span = tracer.startSpan(
        "POST",
        { kind: SpanKind.CLIENT, attributes: { "http.request.method": "POST" } },
        context,
      );
      try {
        const created = await post(order, traceHeaders(trace.setSpan(context, span)));
        span.setAttribute("http.response.status_code", 201);
        return created;
      } catch (error) {
        if (error instanceof OrdersError) {
          if (error.status !== undefined) {
            span.setAttribute("http.response.status_code", error.status);
          }
          span.setStatus({ code: SpanStatusCode.ERROR, message: error.reason });
        }
        throw error;
      } finally {
        span.end();
      }
    },
  };

  async function post(order: OrderRequest, headers: Record<string, string>): Promise<OrderCreated> {
    // One deadline for the whole exchange: connecting, the answer and its body.
    const signal = AbortSignal.timeout(timeoutMs);
    let response: Response;
    try {
      response = await fetch(`${baseUrl}/orders`, {
        method: "POST",
        headers: { "content-type": "application/json", ...headers },
        body: JSON.stringify(order),
        signal,
      });
    } catch (error) {
      throw failure(error, timeoutMs);
    }
    if (response.status === 402) {
      await response.body?.cancel();
      throw new OrdersError("payment_declined", "orders answered 402: payment declined", 402);
    }
    if (!response.ok) {
      await response.body?.cancel(); // free the connection; the body is not needed
      throw new OrdersError("error_status", `orders answered ${response.status}`, response.status);
    }
    let body: unknown;
    try {
      body = await response.json();
    } catch (error) {
      if (isTimeout(error)) {
        throw failure(error, timeoutMs);
      }
      throw new OrdersError("bad_response", "orders answered with a body that is not JSON");
    }
    if (!isOrderCreated(body)) {
      throw new OrdersError("bad_response", "orders answered without order_id and status");
    }
    return { order_id: body.order_id, status: body.status };
  }
}

function failure(error: unknown, timeoutMs: number): OrdersError {
  if (isTimeout(error)) {
    return new OrdersError("timeout", `no answer from orders within ${timeoutMs} ms`);
  }
  // fetch reports a refused or reset connection as "fetch failed", with the cause inside.
  const cause = error instanceof Error ? error.cause : undefined;
  const code =
    typeof cause === "object" && cause !== null && "code" in cause ? String(cause.code) : "";
  const detail = code || (error instanceof Error ? error.message : String(error));
  return new OrdersError("unreachable", `cannot reach orders (${detail})`);
}

function isTimeout(error: unknown): boolean {
  return error instanceof Error && error.name === "TimeoutError";
}

function isOrderCreated(body: unknown): body is OrderCreated {
  if (typeof body !== "object" || body === null) {
    return false;
  }
  const record = body as Record<string, unknown>;
  return typeof record["order_id"] === "string" && typeof record["status"] === "string";
}
