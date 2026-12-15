/**
 * The storefront's HTTP API (ADR 0014). JSON in and out, snake_case fields, money in
 * whole cents. Errors answer `{"error": "<code>", "message": "<text>"}`.
 *
 *   GET    /healthz                         liveness, for Compose and Kubernetes
 *   GET    /products                        the catalogue
 *   GET    /products/:productId
 *   POST   /cart                            a new, empty cart
 *   GET    /cart/:cartId
 *   POST   /cart/:cartId/items              {"product_id", "quantity"}: add to the cart
 *   DELETE /cart/:cartId/items/:productId
 *   POST   /checkout                        {"cart_id"}: place the order with shop-orders
 *   GET    /metrics                         Prometheus metrics (ADR 0017)
 *          /admin/...                       fault hooks, with FAULT_TOKEN (ADR 0018)
 */
import { randomUUID } from "node:crypto";

import {
  ROOT_CONTEXT,
  SpanKind,
  SpanStatusCode,
  trace,
  type Context,
  type Span,
} from "@opentelemetry/api";
import { TracerProvider } from "@opentelemetry/sdk-trace";
import Fastify, {
  LogController,
  type FastifyBaseLogger,
  type FastifyError,
  type FastifyInstance,
  type FastifyReply,
} from "fastify";

import { MAX_QUANTITY, CartStore } from "./carts.ts";
import { PRODUCTS, findProduct } from "./catalog.ts";
import { SERVICE, type Config } from "./config.ts";
import { Faults, adminRoutes, startLeaking } from "./faults.ts";
import { createLogger } from "./logger.ts";
import { OrdersError, httpOrdersClient, type OrdersClient } from "./orders.ts";
import { METRICS_PATH, Metrics, callerContext } from "./telemetry.ts";

export interface AppOptions {
  readonly config: Config;
  /** Replaced in tests; by default, HTTP to `config.ordersUrl`. */
  readonly orders?: OrdersClient;
  readonly logger?: FastifyBaseLogger;
  /** Replaced in tests to record spans; by default, one that only makes IDs. */
  readonly tracerProvider?: TracerProvider;
  /** Replaced in tests, with a fake clock or exit. */
  readonly faults?: Faults;
}

/** A request's server span, and the context that holds it (the parent of its calls). */
interface RequestTrace {
  readonly span: Span;
  readonly context: Context;
}

declare module "fastify" {
  interface FastifyRequest {
    /** Set by the first hook; null for the requests that are not traced: scrapes of
     * /metrics and the fault hooks. */
    otel: RequestTrace | null;
  }
  interface FastifyContextConfig {
    /** Not the shop's traffic: not logged, traced or counted (the fault hooks). */
    untracked?: boolean;
  }
}

/** Routes the faults do not reach: the probe, and Prometheus' scrapes. */
const UNFAULTED = new Set(["/healthz", METRICS_PATH]);

const ID = { type: "string", minLength: 1, maxLength: 64 } as const;

/** Fastify's own log lines, in the shared format: fixed text, values in fields. */
class ShopLogController extends LogController {
  constructor() {
    // Fastify logs two nested lines per request; one flat line is written by the
    // onResponse hook in buildApp instead.
    super({ disableRequestLogging: true, requestIdLogLabel: "request_id" });
  }

  override serverListening(logger: FastifyBaseLogger, _server: unknown, address: string): void {
    logger.info({ address }, "storefront started"); // Fastify's text has the address inside
  }
}

export function buildApp(options: AppOptions): FastifyInstance {
  const { config } = options;
  const tracing = options.tracerProvider ?? new TracerProvider();
  const tracer = tracing.getTracer(SERVICE);
  const metrics = new Metrics();
  const orders =
    options.orders ?? httpOrdersClient(config.ordersUrl, config.ordersTimeoutMs, tracer);
  const carts = new CartStore(config.maxCarts);
  const faults = options.faults ?? new Faults();

  const app = Fastify({
    loggerInstance: options.logger ?? createLogger(config.logLevel),
    logController: new ShopLogController(),
    requestIdHeader: "x-request-id", // kept from the caller when it sends one
    genReqId: () => randomUUID(),
  });

  app.decorateRequest("otel", null);

  // The first hook: the request's span (continuing the caller's trace, if any), and its
  // IDs on every line the request logs (ADR 0017).
  app.addHook("onRequest", async (request, reply) => {
    if (request.routeOptions.url === METRICS_PATH || request.routeOptions.config.untracked) {
      return; // Prometheus' scrapes and the fault hooks are not the shop's traffic
    }
    const route = request.routeOptions.url; // the pattern, such as /cart/:cartId
    const parent = callerContext(request.headers);
    const span = tracer.startSpan(
      route === undefined ? request.method : `${request.method} ${route}`,
      {
        kind: SpanKind.SERVER,
        attributes: {
          "http.request.method": request.method,
          ...(route === undefined ? {} : { "http.route": route }),
        },
      },
      parent,
    );
    request.otel = { span, context: trace.setSpan(parent, span) };
    const { traceId, spanId } = span.spanContext();
    request.log = request.log.child({ trace_id: traceId, span_id: spanId });
    reply.log = request.log;
  });

  // The faults in force (ADR 0018), on the shop's routes only: first the latency, then
  // perhaps an error, which the error handler logs and answers as it would a bug's.
  app.addHook("onRequest", async (request) => {
    const route = request.routeOptions.url; // undefined: no route matched
    if (route === undefined || UNFAULTED.has(route) || request.routeOptions.config.untracked) {
      return;
    }
    await faults.strike();
  });

  if (config.faultToken !== "") {
    void app.register(adminRoutes(faults, config.faultToken));
    const leaking = startLeaking(faults);
    app.addHook("onClose", async () => clearInterval(leaking));
  }

  // The last hook: one "request completed" line, the duration metric, the end of the span.
  app.addHook("onResponse", async (request, reply) => {
    if (request.otel === null) {
      return; // a scrape of /metrics, or a fault hook
    }
    const route = request.routeOptions.url ?? null; // the pattern, such as /cart/:cartId
    const status = reply.statusCode;
    const fields = {
      method: request.method,
      route,
      status_code: status,
      duration_ms: Math.round(reply.elapsedTime * 100) / 100,
    };
    // 5xx means the shop failed; a 4xx is the client's mistake and stays at info.
    if (status >= 500) {
      request.log.error(fields, "request completed");
    } else {
      request.log.info(fields, "request completed");
    }
    metrics.observe(request.method, route, status, reply.elapsedTime / 1000);
    const { span } = request.otel;
    span.setAttribute("http.response.status_code", status);
    if (status >= 500) {
      span.setStatus({ code: SpanStatusCode.ERROR });
    }
    span.end();
  });

  if (options.tracerProvider === undefined) {
    // Nothing to flush yet; with an exporter (a trace backend, later), the last spans
    // would be sent here.
    app.addHook("onClose", async () => tracing.shutdown());
  }

  app.setErrorHandler(async (error: FastifyError, request, reply) => {
    // Fastify's own 4xx errors: a body that fails the schema or is not JSON, a wrong
    // content type, a body too large. The client's mistake, so not logged as an error.
    const status = error.statusCode ?? 500;
    if (status >= 400 && status < 500) {
      return reply.code(status).send(problem("invalid_request", error.message));
    }
    request.log.error({ err: error }, "unexpected error");
    return reply.code(500).send(problem("internal", "something went wrong"));
  });

  app.setNotFoundHandler(async (request, reply) =>
    reply.code(404).send(problem("not_found", `no route for ${request.method} ${request.url}`)),
  );

  app.get("/healthz", async () => ({ status: "ok" }));

  app.get(METRICS_PATH, async (_request, reply) =>
    reply.type(metrics.contentType).send(await metrics.render()),
  );

  app.get("/products", async () => ({ products: PRODUCTS }));

  app.get<{ Params: { productId: string } }>(
    "/products/:productId",
    { schema: { params: { type: "object", properties: { productId: ID } } } },
    async (request, reply) => {
      const product = findProduct(request.params.productId);
      return product ?? productNotFound(reply);
    },
  );

  app.post("/cart", async (request, reply) => {
    const { cartId, evicted } = carts.create();
    if (evicted !== undefined) {
      request.log.debug({ cart_id: evicted }, "cart dropped to make room");
    }
    request.log.info({ cart_id: cartId }, "cart created");
    return reply.code(201).send(carts.view(cartId));
  });

  app.get<{ Params: { cartId: string } }>(
    "/cart/:cartId",
    { schema: { params: { type: "object", properties: { cartId: ID } } } },
    async (request, reply) => carts.view(request.params.cartId) ?? cartNotFound(reply),
  );

  app.post<{ Params: { cartId: string }; Body: { product_id: string; quantity: number } }>(
    "/cart/:cartId/items",
    {
      schema: {
        params: { type: "object", properties: { cartId: ID } },
        body: {
          type: "object",
          required: ["product_id", "quantity"],
          properties: {
            product_id: ID,
            quantity: { type: "integer", minimum: 1, maximum: MAX_QUANTITY },
          },
        },
      },
    },
    async (request, reply) => {
      const { cartId } = request.params;
      const { product_id: productId, quantity } = request.body;
      const result = carts.add(cartId, productId, quantity);
      switch (result) {
        case "no_cart":
          return cartNotFound(reply);
        case "no_product":
          return productNotFound(reply);
        case "quantity_limit":
          return reply
            .code(409)
            .send(problem("quantity_limit", `at most ${MAX_QUANTITY} of one product per cart`));
        case "added":
          request.log.info(
            { cart_id: cartId, product_id: productId, quantity },
            "item added to cart",
          );
          return carts.view(cartId);
      }
    },
  );

  app.delete<{ Params: { cartId: string; productId: string } }>(
    "/cart/:cartId/items/:productId",
    { schema: { params: { type: "object", properties: { cartId: ID, productId: ID } } } },
    async (request, reply) => {
      const { cartId, productId } = request.params;
      if (!carts.remove(cartId, productId)) {
        return carts.view(cartId) === undefined
          ? cartNotFound(reply)
          : reply.code(404).send(problem("item_not_found", "that product is not in the cart"));
      }
      request.log.info({ cart_id: cartId, product_id: productId }, "item removed from cart");
      return carts.view(cartId);
    },
  );

  app.post<{ Body: { cart_id: string } }>(
    "/checkout",
    {
      schema: {
        body: { type: "object", required: ["cart_id"], properties: { cart_id: ID } },
      },
    },
    async (request, reply) => {
      const cartId = request.body.cart_id;
      const cart = carts.view(cartId);
      if (cart === undefined) {
        return cartNotFound(reply);
      }
      if (cart.items.length === 0) {
        return reply.code(409).send(problem("cart_empty", "the cart has no items"));
      }
      const order = {
        cart_id: cartId,
        items: cart.items.map((line) => ({
          product_id: line.product_id,
          quantity: line.quantity,
          unit_price_cents: line.unit_price_cents,
        })),
        total_cents: cart.total_cents,
        currency: cart.currency,
      };
      request.log.info(
        { cart_id: cartId, items: order.items.length, total_cents: order.total_cents },
        "checkout started",
      );
      const started = performance.now();
      try {
        const created = await orders.createOrder(order, request.otel?.context ?? ROOT_CONTEXT);
        carts.delete(cartId);
        request.log.info(
          { cart_id: cartId, order_id: created.order_id, duration_ms: since(started) },
          "order placed",
        );
        return reply.code(201).send({
          order_id: created.order_id,
          status: created.status,
          total_cents: order.total_cents,
          currency: order.currency,
        });
      } catch (error) {
        if (!(error instanceof OrdersError)) {
          throw error;
        }
        // The cart is kept in both cases, so the customer can try again.
        if (error.reason === "payment_declined") {
          // The customer's card, not the shop, said no: a warning, and 402 for the customer.
          request.log.warn({ cart_id: cartId, duration_ms: since(started) }, "payment declined");
          return reply.code(402).send(problem("payment_declined", "the payment was declined"));
        }
        request.log.error(
          {
            cart_id: cartId,
            reason: error.reason,
            upstream_status: error.status,
            duration_ms: since(started),
            detail: error.message,
          },
          "checkout failed",
        );
        return reply
          .code(error.reason === "timeout" ? 504 : 502)
          .send(problem(`orders_${error.reason}`, "the order could not be placed; try again"));
      }
    },
  );

  return app;
}

function problem(error: string, message: string): { error: string; message: string } {
  return { error, message };
}

function cartNotFound(reply: FastifyReply): FastifyReply {
  return reply.code(404).send(problem("cart_not_found", "no cart with that ID"));
}

function productNotFound(reply: FastifyReply): FastifyReply {
  return reply.code(404).send(problem("product_not_found", "no product with that ID"));
}

function since(started: number): number {
  return Math.round((performance.now() - started) * 100) / 100;
}
