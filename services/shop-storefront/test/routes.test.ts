import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { MAX_QUANTITY } from "../src/carts.ts";
import { PRODUCTS } from "../src/catalog.ts";
import { startShop, type Shop } from "./helpers.ts";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

let shop: Shop;
beforeEach(async () => {
  shop = await startShop();
});
afterEach(async () => {
  await shop.close();
});

/** A new cart's ID, after adding the given products. */
async function cartWith(...items: [productId: string, quantity: number][]): Promise<string> {
  const created = await shop.http.post("/cart").expect(201);
  const cartId = created.body.cart_id as string;
  for (const [productId, quantity] of items) {
    await shop.http
      .post(`/cart/${cartId}/items`)
      .send({ product_id: productId, quantity })
      .expect(200);
  }
  return cartId;
}

describe("catalogue", () => {
  it("answers health checks", async () => {
    await shop.http.get("/healthz").expect(200, { status: "ok" });
  });

  it("lists every product, with prices in cents", async () => {
    const response = await shop.http.get("/products").expect(200);
    expect(response.body).toEqual({ products: PRODUCTS });
    expect(response.body.products[0]).toEqual({
      id: "sku-1001",
      name: "Trail running shoes",
      price_cents: 8999,
      currency: "EUR",
    });
  });

  it("shows one product, or 404", async () => {
    await shop.http.get("/products/sku-1002").expect(200, {
      id: "sku-1002",
      name: "Merino wool socks",
      price_cents: 1499,
      currency: "EUR",
    });
    const missing = await shop.http.get("/products/sku-9999").expect(404);
    expect(missing.body.error).toBe("product_not_found");
  });

  it("answers 404 in the same shape for a route that does not exist", async () => {
    const response = await shop.http.get("/basket").expect(404);
    expect(response.body).toEqual({ error: "not_found", message: "no route for GET /basket" });
  });
});

describe("cart", () => {
  it("starts empty", async () => {
    const response = await shop.http.post("/cart").expect(201);
    expect(response.body).toEqual({
      cart_id: expect.stringMatching(UUID),
      items: [],
      total_cents: 0,
      currency: "EUR",
    });
  });

  it("adds items and keeps the total", async () => {
    const cartId = await cartWith(["sku-1002", 2]);
    const response = await shop.http
      .post(`/cart/${cartId}/items`)
      .send({ product_id: "sku-1005", quantity: 1 })
      .expect(200);
    expect(response.body.items).toHaveLength(2);
    expect(response.body.total_cents).toBe(2 * 1499 + 3995);

    const viewed = await shop.http.get(`/cart/${cartId}`).expect(200);
    expect(viewed.body).toEqual(response.body);
  });

  it("removes an item, then says it is not there", async () => {
    const cartId = await cartWith(["sku-1001", 1]);
    const removed = await shop.http.delete(`/cart/${cartId}/items/sku-1001`).expect(200);
    expect(removed.body.items).toEqual([]);
    expect(removed.body.total_cents).toBe(0);

    const again = await shop.http.delete(`/cart/${cartId}/items/sku-1001`).expect(404);
    expect(again.body.error).toBe("item_not_found");
  });

  it("answers 404 for a cart that does not exist", async () => {
    for (const request of [
      shop.http.get("/cart/no-such-cart"),
      shop.http.post("/cart/no-such-cart/items").send({ product_id: "sku-1001", quantity: 1 }),
      shop.http.delete("/cart/no-such-cart/items/sku-1001"),
    ]) {
      const response = await request.expect(404);
      expect(response.body.error).toBe("cart_not_found");
    }
  });

  it("refuses a product that does not exist", async () => {
    const cartId = await cartWith();
    const response = await shop.http
      .post(`/cart/${cartId}/items`)
      .send({ product_id: "sku-9999", quantity: 1 })
      .expect(404);
    expect(response.body.error).toBe("product_not_found");
  });

  it(`refuses more than ${MAX_QUANTITY} of one product`, async () => {
    const cartId = await cartWith(["sku-1008", MAX_QUANTITY - 1]);
    const response = await shop.http
      .post(`/cart/${cartId}/items`)
      .send({ product_id: "sku-1008", quantity: 2 })
      .expect(409);
    expect(response.body.error).toBe("quantity_limit");
  });

  it.each([
    ["no quantity", { product_id: "sku-1001" }],
    ["no product", { quantity: 1 }],
    ["an empty product ID", { product_id: "", quantity: 1 }],
    ["zero", { product_id: "sku-1001", quantity: 0 }],
    ["too many at once", { product_id: "sku-1001", quantity: MAX_QUANTITY + 1 }],
    ["half an item", { product_id: "sku-1001", quantity: 1.5 }],
    ["a word for a number", { product_id: "sku-1001", quantity: "two" }],
  ])("answers 400 for a body with %s", async (_case, body) => {
    const cartId = await cartWith();
    const response = await shop.http.post(`/cart/${cartId}/items`).send(body).expect(400);
    expect(response.body).toEqual({ error: "invalid_request", message: expect.any(String) });
  });

  it("answers 4xx, not 500, for a body that is not JSON", async () => {
    const cartId = await cartWith();
    const broken = await shop.http
      .post(`/cart/${cartId}/items`)
      .set("content-type", "application/json")
      .send("{not json")
      .expect(400);
    expect(broken.body.error).toBe("invalid_request");

    const wrongType = await shop.http
      .post(`/cart/${cartId}/items`)
      .set("content-type", "text/csv")
      .send("sku-1001,1")
      .expect(415);
    expect(wrongType.body.error).toBe("invalid_request");
  });
});

describe("cart memory", () => {
  it("drops the least recently used cart past MAX_CARTS", async () => {
    await shop.close();
    shop = await startShop({ config: { maxCarts: 2 } });

    const first = await cartWith();
    const second = await cartWith();
    await shop.http.get(`/cart/${first}`).expect(200); // used again: second is now the oldest
    await cartWith();

    await shop.http.get(`/cart/${first}`).expect(200);
    await shop.http.get(`/cart/${second}`).expect(404);
  });
});
