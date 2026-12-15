/** The products on sale: fixed, made-up data. Prices are whole cents (ADR 0014). */

export const CURRENCY = "EUR";

export interface Product {
  readonly id: string;
  readonly name: string;
  readonly price_cents: number;
  readonly currency: string;
}

export const PRODUCTS: readonly Product[] = [
  { id: "sku-1001", name: "Trail running shoes", price_cents: 8_999, currency: CURRENCY },
  { id: "sku-1002", name: "Merino wool socks", price_cents: 1_499, currency: CURRENCY },
  { id: "sku-1003", name: "Insulated water bottle", price_cents: 2_450, currency: CURRENCY },
  { id: "sku-1004", name: "Ultralight rain jacket", price_cents: 12_900, currency: CURRENCY },
  { id: "sku-1005", name: "Headlamp, 400 lumen", price_cents: 3_995, currency: CURRENCY },
  { id: "sku-1006", name: "Daypack, 22 litres", price_cents: 6_450, currency: CURRENCY },
  { id: "sku-1007", name: "Trekking poles (pair)", price_cents: 7_900, currency: CURRENCY },
  { id: "sku-1008", name: "Energy bars (box of 12)", price_cents: 1_899, currency: CURRENCY },
];

const BY_ID = new Map(PRODUCTS.map((product) => [product.id, product]));

export function findProduct(id: string): Product | undefined {
  return BY_ID.get(id);
}
