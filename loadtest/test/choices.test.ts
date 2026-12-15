import { describe, expect, it } from "vitest";

import { JOURNEY_MIX, between, pickJourney, pickSome, thinkSeconds } from "../src/choices.ts";
import { mulberry32 } from "../src/profile.ts";

describe("pickJourney", () => {
  it("follows the mix: half browse, a quarter abandon a cart, a fifth buy", () => {
    expect(JOURNEY_MIX.reduce((sum, [, share]) => sum + share, 0)).toBeCloseTo(1);
    expect([0, 0.49, 0.5, 0.74, 0.75, 0.94, 0.95, 0.999].map(pickJourney)).toEqual([
      "browse",
      "browse",
      "abandon_cart",
      "abandon_cart",
      "buy",
      "buy",
      "mistakes",
      "mistakes",
    ]);
  });

  it("gives each journey its share of many draws", () => {
    const random = mulberry32(3);
    const counts = new Map<string, number>();
    for (let i = 0; i < 20_000; i++) {
      const journey = pickJourney(random());
      counts.set(journey, (counts.get(journey) ?? 0) + 1);
    }

    for (const [journey, share] of JOURNEY_MIX) {
      expect((counts.get(journey) ?? 0) / 20_000).toBeCloseTo(share, 1);
    }
  });
});

describe("between", () => {
  it("gives every whole number from min to max, both included", () => {
    expect([0, 0.33, 0.34, 0.66, 0.67, 0.9999].map((draw) => between(1, 3, draw))).toEqual([
      1, 1, 2, 2, 3, 3,
    ]);
  });
});

describe("pickSome", () => {
  it("picks different items, all of them at most", () => {
    const random = mulberry32(5);
    const items = ["a", "b", "c", "d"];

    const some = pickSome(items, 3, random);
    expect(some).toHaveLength(3);
    expect(new Set(some).size).toBe(3);
    expect(some.every((item) => items.includes(item))).toBe(true);
    expect(new Set(pickSome(items, 10, random))).toEqual(new Set(items));
    expect(pickSome([], 2, random)).toEqual([]);
    expect(items).toEqual(["a", "b", "c", "d"]); // not changed
  });
});

describe("thinkSeconds", () => {
  it("is 1 to 5 seconds, times the scale", () => {
    expect(thinkSeconds(1, 0)).toBe(1);
    expect(thinkSeconds(1, 0.5)).toBe(3);
    expect(thinkSeconds(2, 0.5)).toBe(6);
    expect(thinkSeconds(0, 0.9)).toBe(0);
  });
});
