/**
 * The shopping journeys (ADR 0019): what one simulated visitor does, step by step, with
 * a pause between steps. Every request is tagged with its route and journey, and checked
 * against what a working shop answers, so the k6 summary shows which steps went wrong.
 *
 * No `traceparent` is sent: each request starts its own trace in the storefront, as the
 * detector reads one request at a time (PLAN, "Sequence model, per trace").
 */
import { check, sleep } from "k6";
import http, { type Response } from "k6/http";

import { between, pickSome, thinkSeconds, type Journey } from "./choices.ts";

/** What a journey needs to know. */
export interface Visit {
  /** The storefront, without a trailing slash. */
  readonly baseUrl: string;
  /** Multiplies the pauses: 1 is 1 to 5 s, 0 is none. */
  readonly thinkScale: number;
}

/** A shopper gives up on a request after this long. */
const REQUEST_TIMEOUT = "10s";
/** A product ID and a cart ID that do not exist. */
const NO_SUCH_PRODUCT = "sku-0000";
const NO_SUCH_CART = "00000000-0000-4000-8000-000000000000";

export function runJourney(journey: Journey, visit: Visit): void {
  const shopper = new Shopper(visit, journey);
  switch (journey) {
    case "browse":
      return browse(shopper);
    case "abandon_cart":
      return abandonCart(shopper);
    case "buy":
      return buy(shopper);
    case "mistakes":
      return mistakes(shopper);
  }
}

/** Looks at the products, then at 1 to 4 of them, and leaves. */
function browse(shopper: Shopper): void {
  const products = shopper.listProducts();
  for (const id of pickSome(products, between(1, 4, Math.random()), Math.random)) {
    shopper.viewProduct(id);
  }
}

/** Fills a cart, sometimes takes an item out again or looks at it, and leaves. */
function abandonCart(shopper: Shopper): void {
  const cart = fillCart(shopper);
  if (cart === undefined) {
    return;
  }
  const [first] = cart.productIds;
  if (first !== undefined && Math.random() < 0.3) {
    shopper.removeItem(cart.cartId, first);
  }
  if (Math.random() < 0.5) {
    shopper.viewCart(cart.cartId);
  }
}

/** Fills a cart, looks at it and checks out. If checkout fails on the shop's side, tries
 * once more after a while, as a customer would. */
function buy(shopper: Shopper): void {
  const cart = fillCart(shopper);
  if (cart === undefined) {
    return;
  }
  shopper.viewCart(cart.cartId);
  const status = shopper.checkout(cart.cartId);
  if (status === 502 || status === 504) {
    shopper.pause();
    shopper.checkout(cart.cartId);
  }
}

/** One or two requests a working shop refuses: a product or cart that does not exist,
 * a quantity of 0, more of one product than a cart may hold. */
function mistakes(shopper: Shopper): void {
  const products = shopper.listProducts();
  const mistakesToMake: (() => void)[] = [
    () => shopper.expectRefusal("GET", "/products/:productId", `/products/${NO_SUCH_PRODUCT}`),
    () => shopper.expectRefusal("GET", "/cart/:cartId", `/cart/${NO_SUCH_CART}`),
    () => shopper.expectRefusal("POST", "/checkout", "/checkout", { cart_id: NO_SUCH_CART }),
    () => {
      const cartId = shopper.newCart();
      const [productId] = products;
      if (cartId !== undefined && productId !== undefined) {
        const items = `/cart/${cartId}/items`;
        shopper.expectRefusal("POST", "/cart/:cartId/items", items, {
          product_id: productId,
          quantity: Math.random() < 0.5 ? 0 : 11, // 0, or past the limit of 10
        });
      }
    },
  ];
  for (const mistake of pickSome(mistakesToMake, between(1, 2, Math.random()), Math.random)) {
    mistake();
  }
}

/** Looks at the products, then at one or two, makes a cart and adds 1 to 3 of them. */
function fillCart(shopper: Shopper): { cartId: string; productIds: string[] } | undefined {
  const products = shopper.listProducts();
  for (const id of pickSome(products, between(1, 2, Math.random()), Math.random)) {
    shopper.viewProduct(id);
  }
  const cartId = shopper.newCart();
  if (cartId === undefined || products.length === 0) {
    return undefined; // the shop is failing: the visitor leaves
  }
  const productIds = pickSome(products, between(1, 3, Math.random()), Math.random);
  for (const productId of productIds) {
    shopper.addItem(cartId, productId, between(1, 3, Math.random()));
  }
  return { cartId, productIds };
}

/** One visitor: each step is a request, then a pause. */
class Shopper {
  readonly #visit: Visit;
  readonly #journey: Journey;

  constructor(visit: Visit, journey: Journey) {
    this.#visit = visit;
    this.#journey = journey;
  }

  /** The IDs in the catalogue; none if the shop did not answer. */
  listProducts(): string[] {
    const response = this.#send("GET", "/products", "/products");
    this.#expect(response, "products listed", [200]);
    const products = field(response, "products");
    return Array.isArray(products)
      ? products.flatMap((product) => {
          const id = isObject(product) ? product["id"] : undefined;
          return typeof id === "string" ? [id] : [];
        })
      : [];
  }

  viewProduct(productId: string): void {
    const response = this.#send("GET", "/products/:productId", `/products/${productId}`);
    this.#expect(response, "product shown", [200]);
  }

  /** The new cart's ID; undefined if the shop did not make one. */
  newCart(): string | undefined {
    const response = this.#send("POST", "/cart", "/cart");
    this.#expect(response, "cart created", [201]);
    const cartId = field(response, "cart_id");
    return typeof cartId === "string" ? cartId : undefined;
  }

  addItem(cartId: string, productId: string, quantity: number): void {
    const path = `/cart/${cartId}/items`;
    const response = this.#send("POST", "/cart/:cartId/items", path, {
      product_id: productId,
      quantity,
    });
    this.#expect(response, "item added", [200]);
  }

  removeItem(cartId: string, productId: string): void {
    const path = `/cart/${cartId}/items/${productId}`;
    const response = this.#send("DELETE", "/cart/:cartId/items/:productId", path);
    this.#expect(response, "item removed", [200]);
  }

  viewCart(cartId: string): void {
    const response = this.#send("GET", "/cart/:cartId", `/cart/${cartId}`);
    this.#expect(response, "cart shown", [200]);
  }

  /** The checkout's status: 201 placed, 402 declined by the card (both normal), 5xx
   * when the shop failed. */
  checkout(cartId: string): number {
    const response = this.#send("POST", "/checkout", "/checkout", { cart_id: cartId });
    this.#expect(response, "order placed or declined", [201, 402]);
    return response.status;
  }

  /** A request the shop should refuse with a 4xx. */
  expectRefusal(method: string, route: string, path: string, body?: object): void {
    const response = this.#send(method, route, path, body);
    check(
      response,
      { "mistake refused": (r) => r.status >= 400 && r.status < 500 },
      { journey: this.#journey },
    );
  }

  pause(): void {
    sleep(thinkSeconds(this.#visit.thinkScale, Math.random()));
  }

  /** Sends a request, then pauses. `route` names it in the metrics, such as
   * "/cart/:cartId": a tag per cart ID would add a time series per cart. */
  #send(method: string, route: string, path: string, body?: object): Response {
    const response = http.request(
      method,
      this.#visit.baseUrl + path,
      body === undefined ? null : JSON.stringify(body),
      {
        headers: body === undefined ? {} : { "content-type": "application/json" },
        tags: { name: `${method} ${route}`, journey: this.#journey },
        timeout: REQUEST_TIMEOUT,
      },
    );
    this.pause();
    return response;
  }

  #expect(response: Response, what: string, statuses: readonly number[]): void {
    check(response, { [what]: (r) => statuses.includes(r.status) }, { journey: this.#journey });
  }
}

/** A field of a JSON object answer; undefined if the answer is not one. */
function field(response: Response, name: string): unknown {
  try {
    const body: unknown = response.json();
    return isObject(body) ? body[name] : undefined;
  } catch {
    return undefined; // not JSON: no answer at all, or an error page
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
