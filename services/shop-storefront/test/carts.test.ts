import { describe, expect, it } from "vitest";

import { CartStore, MAX_QUANTITY } from "../src/carts.ts";

describe("CartStore", () => {
  it("adds up lines and the total in cents", () => {
    const carts = new CartStore(10);
    const { cartId } = carts.create();

    expect(carts.add(cartId, "sku-1002", 2)).toBe("added"); // socks, 14.99
    expect(carts.add(cartId, "sku-1003", 1)).toBe("added"); // bottle, 24.50
    expect(carts.add(cartId, "sku-1002", 1)).toBe("added"); // one more pair

    expect(carts.view(cartId)).toEqual({
      cart_id: cartId,
      items: [
        {
          product_id: "sku-1002",
          name: "Merino wool socks",
          quantity: 3,
          unit_price_cents: 1499,
          line_total_cents: 4497,
        },
        {
          product_id: "sku-1003",
          name: "Insulated water bottle",
          quantity: 1,
          unit_price_cents: 2450,
          line_total_cents: 2450,
        },
      ],
      total_cents: 6947,
      currency: "EUR",
    });
  });

  it("refuses unknown carts and products, and more than the limit of one product", () => {
    const carts = new CartStore(10);
    const { cartId } = carts.create();

    expect(carts.add("no-such-cart", "sku-1001", 1)).toBe("no_cart");
    expect(carts.add(cartId, "sku-9999", 1)).toBe("no_product");
    expect(carts.add(cartId, "sku-1001", MAX_QUANTITY)).toBe("added");
    expect(carts.add(cartId, "sku-1001", 1)).toBe("quantity_limit");
    expect(carts.view(cartId)?.items[0]?.quantity).toBe(MAX_QUANTITY);
  });

  it("removes a line, and says when there was nothing to remove", () => {
    const carts = new CartStore(10);
    const { cartId } = carts.create();
    carts.add(cartId, "sku-1001", 1);

    expect(carts.remove(cartId, "sku-1001")).toBe(true);
    expect(carts.remove(cartId, "sku-1001")).toBe(false);
    expect(carts.remove("no-such-cart", "sku-1001")).toBe(false);
    expect(carts.view(cartId)?.items).toEqual([]);
  });

  it("drops the least recently used cart when full", () => {
    const carts = new CartStore(2);
    const first = carts.create().cartId;
    const second = carts.create().cartId;
    carts.view(first); // used again: now the second is the oldest

    const { cartId: third, evicted } = carts.create();

    expect(evicted).toBe(second);
    expect(carts.size).toBe(2);
    expect(carts.view(second)).toBeUndefined();
    expect(carts.view(first)).toBeDefined();
    expect(carts.view(third)).toBeDefined();
  });
});
