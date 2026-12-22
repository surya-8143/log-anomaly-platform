/**
 * Each service's colour, a series slot of index.css (ADR 0064). The colour follows the
 * service, never its place in a list: the shop's three services always have the first
 * three slots, which the dataviz validator passed together for any chart form.
 */
const SHOP = ["shop-storefront", "shop-orders", "shop-payments"];
const SLOTS = 8;

/** The services in colour order: the shop's first, then any other by name. */
export function inOrder(services: Iterable<string>): string[] {
  const all = [...new Set(services)];
  const known = SHOP.filter((service) => all.includes(service));
  const others = all.filter((service) => !SHOP.includes(service)).sort();
  return [...known, ...others];
}

/** A service's colour, as a CSS value; past the eighth slot, the chart's grey. */
export function colorOf(service: string, all: Iterable<string>): string {
  const known = SHOP.indexOf(service);
  const slot =
    known >= 0
      ? known
      : SHOP.length +
        inOrder(all)
          .filter((s) => !SHOP.includes(s))
          .indexOf(service);
  return slot >= 0 && slot < SLOTS ? `var(--series-${slot + 1})` : "var(--chart-reference)";
}
