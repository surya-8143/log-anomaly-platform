import { describe, expect, it } from "vitest";
import {
  barOf,
  inTimeOrder,
  isMoment,
  rise,
  spanOf,
  labelFits,
  tickCount,
  type Lane,
  type TimelineItem,
} from "./timeline";

function item(id: string, start: number, end = start, shape: TimelineItem["shape"] = "bar") {
  return { id, start, end, shape, color: "red", title: id, lines: [] };
}

describe("a timeline", () => {
  it("spans every item, with room on each side", () => {
    const lanes: Lane[] = [
      { id: "a", name: "a", items: [item("a1", 100_000, 160_000)] },
      {
        id: "b",
        name: "b",
        items: [item("b1", 40_000, 40_000, "dot"), item("b2", 200_000, 300_000)],
      },
    ];

    // 260 s of items: 4 % of it (10.4 s) on each side.
    expect(spanOf(lanes)).toEqual([40_000 - 10_400, 300_000 + 10_400]);
    // A lone moment gets the least room: 5 s.
    expect(spanOf([{ id: "c", name: "c", items: [item("c1", 1_000, 1_000, "dot")] }])).toEqual([
      -4_000, 6_000,
    ]);
    expect(spanOf([{ id: "d", name: "d", items: [] }])).toBeNull();
  });

  it("goes through its items in time order, then in lane order", () => {
    const lanes: Lane[] = [
      { id: "a", name: "a", items: [item("a2", 30), item("a1", 10)] },
      { id: "b", name: "b", items: [item("b1", 10), item("b0", 0)] },
    ];

    expect(inTimeOrder(lanes).map((p) => [p.lane, p.item.id])).toEqual([
      [1, "b0"],
      [0, "a1"],
      [1, "b1"],
      [0, "a2"],
    ]);
  });

  it("draws spans 2px short of their end, and at least 3px wide", () => {
    expect(barOf(10, 50)).toEqual({ x: 10, width: 38 });
    expect(barOf(10, 11)).toEqual({ x: 10, width: 3 });
    expect(
      [item("a", 0, 1, "dot"), item("b", 0, 1, "diamond"), item("c", 0, 1, "margin")].map(isMoment),
    ).toEqual([true, true, false]);
  });
});

describe("a lane", () => {
  it("puts its dots under its bars when it has both, and anything else on its middle", () => {
    const both: Lane = {
      id: "a",
      name: "a",
      items: [item("bar", 0, 60), item("dot", 5, 5, "dot")],
    };
    const bars: Lane = {
      id: "b",
      name: "b",
      items: [item("bar", 0, 60), item("margin", 60, 90, "margin")],
    };
    const marks: Lane = {
      id: "c",
      name: "c",
      items: [item("line", 0, 60, "line"), item("diamond", 5, 5, "diamond")],
    };

    expect(both.items.map((i) => rise(both, i))).toEqual([-5, 7]);
    expect(bars.items.map((i) => rise(bars, i))).toEqual([0, 0]);
    expect(marks.items.map((i) => rise(marks, i))).toEqual([0, 0]);
  });
});

describe("a timeline's axis", () => {
  it("asks for fewer ticks when they are written to the second", () => {
    expect(tickCount(640, false)).toBe(10);
    expect(tickCount(640, true)).toBe(7);
    expect(tickCount(50, true)).toBe(2);
  });

  it("leaves out a label the chart's right edge would cut", () => {
    // "23:15:00": 8 figures, 26.4 px each side of its tick; 16 px of room past the plot.
    expect(labelFits(789, "23:15:00", 800)).toBe(true);
    expect(labelFits(790, "23:15:00", 800)).toBe(false);
    expect(labelFits(799, "23:15", 800)).toBe(true);
    expect(labelFits(800, "23:15", 800)).toBe(false);
    expect(labelFits(799.5, "23:15", 800)).toBe(true); // to the pixel
    expect(labelFits(0, "23:15:00", 800)).toBe(true);
  });
});
