/**
 * Shopping carts, in memory. The storefront keeps no database: orders, which must
 * survive a restart, belong to shop-orders (ADR 0014). A cart lost in a restart is
 * an acceptable loss for a demo shop.
 */
import { randomUUID } from "node:crypto";

import { CURRENCY, findProduct } from "./catalog.ts";

/** At most this many of one product in a cart. */
export const MAX_QUANTITY = 10;

export interface CartLine {
  readonly product_id: string;
  readonly name: string;
  readonly quantity: number;
  readonly unit_price_cents: number;
  readonly line_total_cents: number;
}

export interface Cart {
  readonly cart_id: string;
  readonly items: readonly CartLine[];
  readonly total_cents: number;
  readonly currency: string;
}

export type AddResult = "added" | "no_cart" | "no_product" | "quantity_limit";

/**
 * Carts by ID, each a map of product ID to quantity.
 *
 * Bounded: past `maxCarts`, the least recently used cart is dropped. Traffic creates
 * carts that are never checked out, and the memory they take must not grow forever
 * (the "leak memory" fault of task 3.5 is a separate, deliberate switch).
 */
export class CartStore {
  readonly #carts = new Map<string, Map<string, number>>();
  readonly #maxCarts: number;

  constructor(maxCarts: number) {
    this.#maxCarts = maxCarts;
  }

  get size(): number {
    return this.#carts.size;
  }

  /** A new, empty cart; also returns the ID of a cart dropped to make room. */
  create(): { cartId: string; evicted: string | undefined } {
    const cartId = randomUUID();
    this.#carts.set(cartId, new Map());
    let evicted: string | undefined;
    if (this.#carts.size > this.#maxCarts) {
      evicted = this.#carts.keys().next().value; // Maps keep insertion order: oldest first
      if (evicted !== undefined) {
        this.#carts.delete(evicted);
      }
    }
    return { cartId, evicted };
  }

  view(cartId: string): Cart | undefined {
    const lines = this.#touch(cartId);
    if (lines === undefined) {
      return undefined;
    }
    const items: CartLine[] = [];
    for (const [productId, quantity] of lines) {
      const product = findProduct(productId);
      if (product !== undefined) {
        items.push({
          product_id: product.id,
          name: product.name,
          quantity,
          unit_price_cents: product.price_cents,
          line_total_cents: quantity * product.price_cents,
        });
      }
    }
    const total = items.reduce((sum, line) => sum + line.line_total_cents, 0);
    return { cart_id: cartId, items, total_cents: total, currency: CURRENCY };
  }

  add(cartId: string, productId: string, quantity: number): AddResult {
    const lines = this.#touch(cartId);
    if (lines === undefined) {
      return "no_cart";
    }
    if (findProduct(productId) === undefined) {
      return "no_product";
    }
    const total = (lines.get(productId) ?? 0) + quantity;
    if (total > MAX_QUANTITY) {
      return "quantity_limit";
    }
    lines.set(productId, total);
    return "added";
  }

  /** False when the cart or the product in it does not exist. */
  remove(cartId: string, productId: string): boolean {
    const lines = this.#touch(cartId);
    return lines !== undefined && lines.delete(productId);
  }

  delete(cartId: string): void {
    this.#carts.delete(cartId);
  }

  /** The cart's lines, after moving it to the back of the eviction queue. */
  #touch(cartId: string): Map<string, number> | undefined {
    const lines = this.#carts.get(cartId);
    if (lines !== undefined) {
      this.#carts.delete(cartId);
      this.#carts.set(cartId, lines);
    }
    return lines;
  }
}
