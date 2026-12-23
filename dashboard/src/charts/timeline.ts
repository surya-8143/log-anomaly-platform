/**
 * The arithmetic of a timeline (ADR 0066): lanes of things that happened over time, each a
 * span (a bar, a thin line, or a hatched margin) or a moment (a dot or a diamond). Apart
 * from React, so it can be tested alone.
 */

export type Shape = "bar" | "line" | "margin" | "dot" | "diamond";

/** A span or a moment; `end` equals `start` for a moment. Times in epoch milliseconds. */
export interface TimelineItem {
  id: string;
  start: number;
  end: number;
  shape: Shape;
  color: string; // a CSS value: its lane's entity's colour, or a neutral ink
  title: string; // the tooltip's and the table's first words
  lines: readonly string[]; // what else the tooltip and the table say
}

export interface Lane {
  id: string;
  name: string; // written at the lane's left
  items: readonly TimelineItem[];
}

/** A placed item: its lane's index with it. */
export interface Placed {
  lane: number;
  item: TimelineItem;
}

/**
 * The span to draw: from the first item's start to the last one's end, with `pad` of it
 * on each side, and at least `least` ms on each side so a lone moment is not at the edge.
 * Null when there is nothing to draw.
 */
export function spanOf(lanes: readonly Lane[], pad = 0.04, least = 5_000): [number, number] | null {
  let first = Infinity;
  let last = -Infinity;
  for (const lane of lanes) {
    for (const item of lane.items) {
      first = Math.min(first, item.start);
      last = Math.max(last, item.end);
    }
  }
  if (first === Infinity) return null;
  const room = Math.max((last - first) * pad, least);
  return [first - room, last + room];
}

/** Every item in time order, then in lane order: the order the keyboard goes through them. */
export function inTimeOrder(lanes: readonly Lane[]): Placed[] {
  const placed = lanes.flatMap((lane, i) => lane.items.map((item) => ({ lane: i, item })));
  return placed.sort((a, b) => a.item.start - b.item.start || a.lane - b.lane);
}

/**
 * A span's left edge and width in px, from its ends' positions: `gap` px short of its end,
 * so two spans that touch (one minute and the next) stay apart; and at least `least` wide,
 * so a short one can still be seen.
 */
export function barOf(x0: number, x1: number, gap = 2, least = 3): { x: number; width: number } {
  return { x: x0, width: Math.max(least, x1 - x0 - gap) };
}

/**
 * Where an item sits in its lane, in px from the lane's middle: in a lane with both bars
 * and dots, the bars above and the dots below, so a dot never hides on a bar of its own
 * colour; anywhere else, on the middle.
 */
export function rise(lane: Lane, item: TimelineItem): number {
  const both =
    lane.items.some((i) => i.shape === "dot") && lane.items.some((i) => i.shape === "bar");
  if (!both) return 0;
  return item.shape === "dot" ? 7 : -5;
}

/** Whether an item is a moment, drawn as a mark at its start. */
export function isMoment(item: TimelineItem): boolean {
  return item.shape === "dot" || item.shape === "diamond";
}

/**
 * How many ticks a time axis `plotWidth` px wide asks for: one in 64 px, or one in 88 px
 * when they are written to the second ("23:15:00" is wider than "23:15").
 */
export function tickCount(plotWidth: number, toTheSecond: boolean): number {
  return Math.max(2, Math.floor(plotWidth / (toTheSecond ? 88 : 64)));
}

/**
 * Whether a tick's label, centred on it, fits before the chart's right edge (`room` px past
 * the plot): one that would be cut is left out. An 11 px figure is about 6.6 px wide.
 */
export function labelFits(px: number, label: string, plotWidth: number, room = 16): boolean {
  return px + (label.length * 6.6) / 2 <= plotWidth + room;
}
