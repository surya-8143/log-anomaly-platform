import { describe, expect, it } from "vitest";
import { colorOf, inOrder } from "./colors";
import {
  axisNumber,
  bin,
  clock,
  duration,
  offset,
  precise,
  share,
  span,
  tick,
  ticksWritten,
  value,
} from "./format";
import {
  apart,
  decades,
  last,
  lonely,
  nearest,
  powersOfTen,
  spaced,
  times,
  top,
  valueAt,
  withGaps,
} from "./geometry";

const MINUTE = 60_000;

describe("nearest", () => {
  it("snaps to the nearest time, the earlier on a tie", () => {
    const all = [0, 10, 20, 30];

    expect([-5, 0, 4, 5, 6, 26, 99].map((t) => nearest(all, t))).toEqual([0, 0, 0, 0, 1, 3, 3]);
    expect(nearest([], 5)).toBe(-1);
    expect(nearest([7], 100)).toBe(0);
  });
});

describe("withGaps", () => {
  it("breaks the line where a bin is missing, and only there", () => {
    const points = [0, 1, 2, 5, 6].map((m) => ({ t: m * MINUTE, v: m }));

    expect(withGaps(points, MINUTE)).toEqual([
      { t: 0, v: 0 },
      { t: MINUTE, v: 1 },
      { t: 2 * MINUTE, v: 2 },
      { t: 3 * MINUTE, v: null },
      { t: 5 * MINUTE, v: 5 },
      { t: 6 * MINUTE, v: 6 },
    ]);
  });
});

describe("the axis and the labels", () => {
  it("takes every time once, in order, leaving out gaps", () => {
    expect(
      times([
        [
          { t: 2, v: 1 },
          { t: 1, v: null },
        ],
        [
          { t: 2, v: 3 },
          { t: 0, v: 4 },
        ],
      ]),
    ).toEqual([0, 2]);
  });

  it("tops the value axis at the highest value, or 1 when all are 0", () => {
    expect(top([[{ t: 0, v: 3 }], [{ t: 0, v: 12.5 }]])).toBe(12.5);
    expect(top([[{ t: 0, v: 0 }], [{ t: 0, v: null }]])).toBe(1);
  });

  it("puts a log axis's ticks at 0 and each power of ten up to the top", () => {
    expect(powersOfTen(0.4)).toEqual([0, 1]);
    expect(powersOfTen(4.38)).toEqual([0, 1, 10]);
    expect(powersOfTen(10_000)).toEqual([0, 1, 10, 100, 1_000, 10_000]);
  });

  it("drops a tick whose label would touch the one below it", () => {
    const yOf = (tick: number) => 100 - tick * 4; // 4 px a unit, up from 100
    expect(spaced([0, 1, 5, 10, 20], yOf, 14)).toEqual([0, 5, 10, 20]);
    expect(spaced([0, 10, 20], yOf, 14)).toEqual([0, 10, 20]);
    expect(spaced([0, 3, 4], yOf, 14)).toEqual([0, 4]); // measured from the one kept, 0
    expect(spaced([], yOf, 14)).toEqual([]);
  });

  it("tells whether labels are far enough apart to read", () => {
    expect(apart([10, 40, 25], 14)).toBe(true);
    expect(apart([10, 40, 20], 14)).toBe(false);
    expect(apart([10, 24], 14)).toBe(true); // exactly the gap is far enough
  });

  it("finds the last value and the value at a time", () => {
    const points = [
      { t: 0, v: 1 },
      { t: 1, v: 2 },
      { t: 2, v: null },
    ];

    expect(last(points)).toEqual({ t: 1, v: 2 });
    expect([valueAt(points, 1), valueAt(points, 2), valueAt(points, 9)]).toEqual([2, null, null]);
  });

  it("writes numbers in full under 10,000 and compact past it, one style per axis", () => {
    expect([axisNumber(8_000)(2_000), axisNumber(20_000)(2_000), value(12_345)]).toEqual([
      "2,000",
      "2K",
      "12.3K",
    ]);
  });
});

describe("lonely points", () => {
  it("are those with a value and none beside them", () => {
    const points = [
      { t: 0, v: 5 }, // alone at the start
      { t: 1, v: null },
      { t: 2, v: 1 },
      { t: 3, v: 2 },
      { t: 4, v: null },
      { t: 5, v: 7 }, // alone at the end
    ];
    expect(lonely(points)).toEqual([
      { t: 0, v: 5 },
      { t: 5, v: 7 },
    ]);
    expect(lonely([{ t: 0, v: 1 }])).toEqual([{ t: 0, v: 1 }]);
    expect(lonely([{ t: 0, v: null }])).toEqual([]);
  });
});

describe("a ratio axis", () => {
  const of = (...values: (number | null)[]) => [values.map((v, i) => ({ t: i, v }))];

  it("has a tick at each power of ten from the smallest share's to the highest's", () => {
    expect(decades(of(0.04, 0.5, 664))).toEqual([0.01, 0.1, 1, 10, 100, 1000]);
    expect(decades(of(0.2, 1))).toEqual([0.1, 1]); // a power of ten is its own decade
    expect(decades(of(1, 1000))).toEqual([1, 10, 100, 1000]);
  });

  it("goes no lower than its least, and leaves 0 and gaps out", () => {
    expect(decades(of(0, 0.000_02, null, 0.3))).toEqual([0.001, 0.01, 0.1, 1]);
    expect(decades(of(0, 0.2, 1))).toEqual([0.1, 1]); // 0 is not the smallest share
    expect(decades(of(0.000_02), 0.01)).toEqual([0.01, 0.1]);
  });

  it("has two ticks at least, and 0.1 to 1 with nothing to draw", () => {
    expect(decades(of(3, 3))).toEqual([1, 10]);
    expect(decades(of(0, null))).toEqual([0.1, 1]);
    expect(decades([])).toEqual([0.1, 1]);
  });

  it("writes a share in two figures", () => {
    expect([0.25, 0.0384, 1, 1.5, 22.968, 664.775, 1000].map(share)).toEqual([
      "0.25×",
      "0.038×",
      "1×",
      "1.5×",
      "23×",
      "660×",
      "1,000×",
    ]);
  });
});

describe("times", () => {
  // The reader's own locale writes the words; these check what every locale shares.
  it("tick the date at local midnight and the time in 24 hours otherwise", () => {
    expect(tick(new Date(2026, 11, 22, 0, 0))).not.toMatch(/\d:\d/);
    expect(tick(new Date(2026, 11, 22, 0, 0))).toMatch(/22/);
    expect(tick(new Date(2026, 11, 22, 13, 5))).toMatch(/13\D05/);
    expect(tick(new Date(2026, 11, 22, 0, 30))).toMatch(/00\D30/);
  });

  it("write a bin's span, and the time of day to the second", () => {
    const start = new Date(2026, 11, 22, 4, 38).getTime();

    expect(bin(start, 60_000)).toMatch(/04\D38$/);
    expect(bin(start, 4 * 60_000)).toMatch(/04\D38–04\D42$/);
    expect(clock(new Date(2026, 11, 22, 16, 43, 1))).toMatch(/16\D43\D01/);
  });

  it("write a log line's time to the millisecond, and short spans in ms or s", () => {
    expect(precise(new Date(2026, 11, 22, 16, 43, 1, 7))).toMatch(/16\D43\D01\D007$/);
    expect([span(0), span(12.46), span(999), span(1_000), span(1_250)]).toEqual([
      "0 ms",
      "12.5 ms",
      "999 ms",
      "1 s",
      "1.25 s",
    ]);
    expect(offset(12.5)).toBe("+12.5 ms");
  });
});

describe("lengths of time", () => {
  it("are written in seconds under a minute, then in the two largest units", () => {
    expect(
      [
        0, 420, 47_340, 59_940, 59_960, 60_000, 270_000, 300_400, 3_900_000, 3_600_000, 183_600_000,
      ].map(duration),
    ).toEqual([
      "0 s",
      "0.4 s",
      "47.3 s",
      "59.9 s",
      "1 min",
      "1 min",
      "4 min 30 s",
      "5 min",
      "1 h 5 min",
      "1 h",
      "2 d 3 h",
    ]);
    expect(duration(-47_340)).toBe("−47.3 s");
  });

  it("put the seconds on a time axis only when its ticks are under a minute apart", () => {
    const at = (m: number, s = 0) => new Date(2026, 11, 22, 16, m, s);
    const close = [at(0), at(0, 30), at(1)];
    const apart = [at(0), at(1), at(2)];

    expect(ticksWritten(close)(at(0, 30))).toMatch(/16\D00\D30$/);
    expect(ticksWritten(apart)(at(1))).toMatch(/^16\D01$/);
    expect(ticksWritten([at(0)])(at(0))).toMatch(/^16\D00$/);
  });
});

describe("colours", () => {
  it("follow the service, never its place in the list", () => {
    const all = ["shop-payments", "zeta", "shop-storefront", "alpha"];

    expect(inOrder(all)).toEqual(["shop-storefront", "shop-payments", "alpha", "zeta"]);
    expect(colorOf("shop-payments", all)).toBe("var(--series-3)");
    expect(colorOf("shop-payments", ["shop-payments"])).toBe("var(--series-3)");
    expect(colorOf("alpha", all)).toBe("var(--series-4)");
    expect(colorOf("zeta", all)).toBe("var(--series-5)");
  });

  it("are the chart's grey past the eighth slot", () => {
    const all = ["a", "b", "c", "d", "e", "f"];

    expect(colorOf("e", all)).toBe("var(--series-8)");
    expect(colorOf("f", all)).toBe("var(--chart-reference)");
  });
});
