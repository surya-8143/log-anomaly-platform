import { describe, expect, it } from "vitest";
import { RANGES, domainOf, scoreChart, spanTo, volumeChart, type Scores } from "./overview-data";

const T0 = Date.parse("2026-12-22T10:00:00Z");
const at = (minutes: number) => new Date(T0 + minutes * 60_000).toISOString();

function bin(minutes: number, service: string, score: number, lines: number) {
  return {
    start_at: at(minutes),
    service,
    score,
    threshold: 4.38,
    alert: score > 4.38,
    lines,
    errors: 0,
  };
}

const SCORES: Scores = {
  since: at(0),
  until: at(10),
  step_s: 120, // bins of two minutes
  items: [
    bin(0, "shop-orders", 1, 40),
    bin(0, "shop-storefront", 2, 200),
    bin(2, "shop-storefront", 9, 260),
    bin(6, "shop-storefront", 3, 180), // the bin at 4 is missing
  ],
};

describe("the Overview's charts", () => {
  it("asks for the range up to the newest scored minute", () => {
    expect(spanTo("2026-12-22T10:30:00Z", RANGES[0].ms)).toEqual({
      since: "2026-12-22T09:30:00.000Z",
      until: "2026-12-22T10:30:00.000Z",
    });
    expect(RANGES.at(-1)?.ms).toBe(7 * 24 * 3_600_000);
  });

  it("draws a service's score against its threshold, breaking where a bin is missing", () => {
    const { series, reference } = scoreChart(SCORES, "shop-storefront");

    expect(series.map((s) => [s.name, s.color])).toEqual([["Score", "var(--series-1)"]]);
    expect(series[0]?.points.map((p) => [p.t, p.v])).toEqual([
      [T0, 2],
      [T0 + 2 * 60_000, 9],
      [T0 + 4 * 60_000, null],
      [T0 + 6 * 60_000, 3],
    ]);
    expect(reference.name).toBe("Threshold");
    expect(reference.points.filter((p) => p.v !== null).map((p) => p.v)).toEqual([
      4.38, 4.38, 4.38,
    ]);
  });

  it("counts log lines a minute, each service in its own colour", () => {
    const series = volumeChart(SCORES);

    expect(series.map((s) => [s.id, s.name, s.color])).toEqual([
      ["shop-storefront", "storefront", "var(--series-1)"],
      ["shop-orders", "orders", "var(--series-2)"],
    ]);
    expect(series[0]?.points[0]).toEqual({ t: T0, v: 100 }); // 200 lines in 2 minutes
    expect(domainOf(SCORES)).toEqual([T0, T0 + 10 * 60_000]);
  });
});
