/** The log line format every shop service shares (ADR 0014, ADR 0017). */
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { logLine, startShop, type Shop } from "./helpers.ts";

const ISO_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;

let shop: Shop;
beforeEach(async () => {
  shop = await startShop();
});
afterEach(async () => {
  await shop.close();
});

describe("log lines", () => {
  it("write one flat JSON object per request", async () => {
    await shop.http.post("/cart").set("x-request-id", "req-123").expect(201);

    const line = await logLine(shop.lines, { msg: "request completed", request_id: "req-123" });
    expect(line).toEqual({
      level: "info",
      time: expect.stringMatching(ISO_TIME),
      service: "shop-storefront",
      request_id: "req-123",
      trace_id: expect.stringMatching(/^[0-9a-f]{32}$/),
      span_id: expect.stringMatching(/^[0-9a-f]{16}$/),
      method: "POST",
      route: "/cart",
      status_code: 201,
      duration_ms: expect.any(Number),
      msg: "request completed",
    });
    expect(Object.keys(line).slice(0, 6)).toEqual([
      "level",
      "time",
      "service",
      "request_id",
      "trace_id",
      "span_id",
    ]);
  });

  it("carry the request ID on every line of a request", async () => {
    const created = await shop.http.post("/cart").set("x-request-id", "req-456").expect(201);

    const line = await logLine(shop.lines, { msg: "cart created" });
    expect(line).toMatchObject({ request_id: "req-456", cart_id: created.body.cart_id });
  });

  it("make up a request ID when the caller sends none", async () => {
    await shop.http.get("/healthz").expect(200);

    const line = await logLine(shop.lines, { msg: "request completed" });
    expect(line["request_id"]).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("name the route pattern, not the URL, so IDs do not multiply templates", async () => {
    await shop.http.get("/cart/some-cart-id").expect(404);

    const line = await logLine(shop.lines, { msg: "request completed" });
    expect(line).toMatchObject({ route: "/cart/:cartId", status_code: 404, level: "info" });
  });

  it("keep the message fixed and put values in fields", async () => {
    const created = await shop.http.post("/cart").expect(201);
    const cartId = created.body.cart_id as string;
    await shop.http.post(`/cart/${cartId}/items`).send({ product_id: "sku-1003", quantity: 2 });

    const line = await logLine(shop.lines, { msg: "item added to cart" });
    expect(line).toMatchObject({ cart_id: cartId, product_id: "sku-1003", quantity: 2 });
    for (const each of shop.lines()) {
      expect(each["msg"]).not.toContain(cartId);
    }
  });

  it("say where the storefront listens in a field, not in the message", async () => {
    const line = await logLine(shop.lines, { msg: "storefront started" });
    expect(line["address"]).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/);
    // Outside any request: no request or trace to name.
    expect(line).not.toHaveProperty("request_id");
    expect(line).not.toHaveProperty("trace_id");
    expect(line).not.toHaveProperty("span_id");
  });

  it("have no pid or hostname: the container already says where a line came from", async () => {
    await shop.http.get("/healthz").expect(200);

    const line = await logLine(shop.lines, { msg: "request completed" });
    expect(line).not.toHaveProperty("pid");
    expect(line).not.toHaveProperty("hostname");
  });
});
