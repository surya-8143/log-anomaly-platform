/**
 * The random choices a shopper makes: which journey, which products, how many, how long
 * to pause. Pure: each takes its random numbers as arguments, so the tests can fix them.
 */

export type Journey = "browse" | "abandon_cart" | "buy" | "mistakes";

/** Share of the journeys of each kind (ADR 0019). They add up to 1. */
export const JOURNEY_MIX: readonly (readonly [Journey, number])[] = [
  ["browse", 0.5], // looks at a few products, leaves
  ["abandon_cart", 0.25], // fills a cart, leaves
  ["buy", 0.2], // fills a cart, checks out
  ["mistakes", 0.05], // asks for what does not exist: the 4xx every shop sees
];

/** The journey for a draw from 0 to 1. */
export function pickJourney(draw: number): Journey {
  let upTo = 0;
  for (const [journey, share] of JOURNEY_MIX) {
    upTo += share;
    if (draw < upTo) {
      return journey;
    }
  }
  return "browse"; // a draw of (almost) 1, past rounding in the sum
}

/** A whole number from `min` to `max`, both included, for a draw from 0 to 1. */
export function between(min: number, max: number, draw: number): number {
  return Math.min(max, min + Math.floor(draw * (max - min + 1)));
}

/** `count` different items (all of them, if there are fewer), in random order. */
export function pickSome<T>(items: readonly T[], count: number, random: () => number): T[] {
  const pool = [...items];
  const picked: T[] = [];
  while (picked.length < count && pool.length > 0) {
    const [item] = pool.splice(between(0, pool.length - 1, random()), 1);
    picked.push(item as T);
  }
  return picked;
}

/** Seconds a shopper waits between two steps: 1 to 5 s, times `scale`. */
export function thinkSeconds(scale: number, draw: number): number {
  return scale * (1 + 4 * draw);
}
