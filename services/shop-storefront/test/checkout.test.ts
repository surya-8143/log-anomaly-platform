import type { ServerResponse } from "node:http";

import { afterEach, describe, expect, it } from "vitest";

import {
  closedPort,
  fakeOrders,
  json,
  logLine,
  startShop,
  type FakeOrders,
  type Shop,
} from "./helpers.ts";

let shop: Shop | undefined;
let orders: FakeOrders | undefined;
afterEach(async () => {
  await shop?.close();
  await orders?.close();
  shop = undefined;
  orders = undefined;
});

/** The storefront, with checkout calling `ordersUrl`. */
async function start(ordersUrl: string, ordersTimeoutMs = 1_000): Promise<Shop> {
  shop = await startShop({ config: { ordersUrl, ordersTimeoutMs } });
  return shop;
}

/** A cart with two socks and a headlamp: 2 × 14.99 + 39.95 = 69.93 EUR. */
async function fullCart(s: Shop): Promise<string> {
  const created = await s.http.post("/cart").expect(201);
  const cartId = created.body.cart_id as string;
  await s.http.post(`/cart/${cartId}/items`).send({ product_id: "sku-1002", quantity: 2 });
  await s.http.post(`/cart/${cartId}/items`).send({ product_id: "sku-1005", quantity: 1 });
  return cartId;
}

describe("checkout", () => {
  it("places the order with shop-orders and empties the cart", async () => {
    orders = await fakeOrders((_body, response) =>
      json(response, 201, { order_id: "ord-42", status: "pending" }),
    );
    const s = await start(orders.url);
    const cartId = await fullCart(s);

    const response = await s.http.post("/checkout").send({ cart_id: cartId }).expect(201);

    expect(response.body).toEqual({
      order_id: "ord-42",
      status: "pending",
      total_cents: 6993,
      currency: "EUR",
    });
    expect(orders.received).toEqual([
      {
        cart_id: cartId,
        items: [
          { product_id: "sku-1002", quantity: 2, unit_price_cents: 1499 },
          { product_id: "sku-1005", quantity: 1, unit_price_cents: 3995 },
        ],
        total_cents: 6993,
        currency: "EUR",
      },
    ]);
    await s.http.get(`/cart/${cartId}`).expect(404); // checked out: the cart is gone
    const placed = await logLine(s.lines, { msg: "order placed" });
    expect(placed).toMatchObject({ level: "info", cart_id: cartId, order_id: "ord-42" });
  });

  it("does not call shop-orders for a missing, unknown or empty cart", async () => {
    orders = await fakeOrders((_body, response) => json(response, 500, {}));
    const s = await start(orders.url);
    const empty = await s.http.post("/cart").expect(201);

    const missing = await s.http.post("/checkout").send({}).expect(400);
    expect(missing.body.error).toBe("invalid_request");
    const unknown = await s.http.post("/checkout").send({ cart_id: "no-such-cart" }).expect(404);
    expect(unknown.body.error).toBe("cart_not_found");
    const none = await s.http.post("/checkout").send({ cart_id: empty.body.cart_id }).expect(409);
    expect(none.body.error).toBe("cart_empty");

    expect(orders.received).toEqual([]);
  });

  it("answers 402 when the payment is declined, and keeps the cart", async () => {
    orders = await fakeOrders((_body, response) =>
      json(response, 402, { error: "payment_declined", message: "the payment was declined" }),
    );
    const s = await start(orders.url);
    const cartId = await fullCart(s);

    const response = await s.http.post("/checkout").send({ cart_id: cartId }).expect(402);

    expect(response.body).toEqual({
      error: "payment_declined",
      message: "the payment was declined",
    });
    await s.http.get(`/cart/${cartId}`).expect(200); // kept, to try again
    const declined = await logLine(s.lines, { msg: "payment declined" });
    expect(declined).toMatchObject({ level: "warn", cart_id: cartId });
    const completed = await logLine(s.lines, { msg: "request completed", status_code: 402 });
    expect(completed["level"]).toBe("info"); // not the shop's failure
  });
});

describe("checkout when shop-orders fails", () => {
  it.each([
    {
      what: "answers 503",
      answer: (response: ServerResponse) => json(response, 503, { error: "unavailable" }),
      status: 502,
      reason: "error_status",
    },
    {
      what: "answers without an order ID",
      answer: (response: ServerResponse) => json(response, 201, { status: "pending" }),
      status: 502,
      reason: "bad_response",
    },
    {
      what: "answers with a body that is not JSON",
      answer: (response: ServerResponse) => {
        response.writeHead(201, { "content-type": "application/json" });
        response.end("<html>oops</html>");
      },
      status: 502,
      reason: "bad_response",
    },
    {
      what: "answers with JSON that is not an object",
      answer: (response: ServerResponse) => json(response, 201, "pending"),
      status: 502,
      reason: "bad_response",
    },
    {
      what: "does not answer in time",
      answer: () => undefined, // never answers; checkout waits 200 ms
      status: 504,
      reason: "timeout",
    },
    {
      what: "sends its answer's start but not the rest in time",
      answer: (response: ServerResponse) => {
        response.writeHead(201, { "content-type": "application/json" });
        response.write('{"order_id": '); // and then nothing; checkout waits 200 ms in all
      },
      status: 504,
      reason: "timeout",
    },
  ])("answers $status when shop-orders $what, and keeps the cart", async (c) => {
    orders = await fakeOrders((_body, response) => c.answer(response));
    const s = await start(orders.url, 200);
    const cartId = await fullCart(s);

    const response = await s.http.post("/checkout").send({ cart_id: cartId }).expect(c.status);

    expect(response.body).toEqual({
      error: `orders_${c.reason}`,
      message: "the order could not be placed; try again",
    });
    const kept = await s.http.get(`/cart/${cartId}`).expect(200);
    expect(kept.body.total_cents).toBe(6993);
    const failed = await logLine(s.lines, { msg: "checkout failed" });
    expect(failed).toMatchObject({ level: "error", cart_id: cartId, reason: c.reason });
  });

  it("answers 502 when nothing listens at ORDERS_URL", async () => {
    const s = await start(await closedPort());
    const cartId = await fullCart(s);

    const response = await s.http.post("/checkout").send({ cart_id: cartId }).expect(502);

    expect(response.body.error).toBe("orders_unreachable");
    const failed = await logLine(s.lines, { msg: "checkout failed" });
    expect(failed).toMatchObject({
      reason: "unreachable",
      detail: expect.stringContaining("ECONN"),
    });
  });

  it("logs the upstream status", async () => {
    orders = await fakeOrders((_body, response) => json(response, 503, {}));
    const s = await start(orders.url);
    await s.http
      .post("/checkout")
      .send({ cart_id: await fullCart(s) })
      .expect(502);
    const failed = await logLine(s.lines, { msg: "checkout failed" });
    expect(failed).toMatchObject({ upstream_status: 503, detail: "orders answered 503" });
  });

  it("answers 500 for a bug, without showing its details", async () => {
    shop = await startShop({
      orders: {
        createOrder: () => Promise.reject(new TypeError("cannot read 'total' of undefined")),
      },
    });
    const cartId = await fullCart(shop);

    const response = await shop.http.post("/checkout").send({ cart_id: cartId }).expect(500);

    expect(response.body).toEqual({ error: "internal", message: "something went wrong" });
    const logged = await logLine(shop.lines, { msg: "unexpected error" });
    expect(logged).toMatchObject({ level: "error", err: { type: "TypeError" } });
    // A 5xx is the shop's failure, so its request line is an error too (a 4xx stays info).
    const completed = await logLine(shop.lines, { msg: "request completed", status_code: 500 });
    expect(completed["level"]).toBe("error");
  });
});
