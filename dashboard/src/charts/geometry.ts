/** The arithmetic of a time chart, apart from React so it can be tested alone (ADR 0064). */

/** One value at one time; `v` null where there is none, so the line breaks there. */
export interface Point {
  t: number; // epoch milliseconds: a bin's start
  v: number | null;
}

/** The index of the time nearest `t` in `times` (ascending), or -1 if there are none. */
export function nearest(times: readonly number[], t: number): number {
  if (times.length === 0) return -1;
  let low = 0;
  let high = times.length - 1;
  while (low < high) {
    const middle = (low + high) >> 1;
    if ((times[middle] ?? 0) < t) low = middle + 1;
    else high = middle;
  }
  // `low` is the first time at or after t; the one before it may be nearer.
  const before = low - 1;
  if (before >= 0 && t - (times[before] ?? 0) <= (times[low] ?? 0) - t) return before;
  return low;
}

/** The points, with a gap wherever the next one comes more than a step later. */
export function withGaps(points: readonly Point[], stepMs: number): Point[] {
  const out: Point[] = [];
  for (const [i, point] of points.entries()) {
    const previous = points[i - 1];
    if (previous !== undefined && point.t - previous.t > stepMs) {
      out.push({ t: previous.t + stepMs, v: null });
    }
    out.push(point);
  }
  return out;
}

/** Every time any of the point lists has, ascending, each once. */
export function times(lists: Iterable<readonly Point[]>): number[] {
  const all = new Set<number>();
  for (const points of lists) for (const point of points) if (point.v !== null) all.add(point.t);
  return [...all].sort((a, b) => a - b);
}

/** The value axis's top: the highest value, or 1 when there is none above 0. */
export function top(lists: Iterable<readonly Point[]>): number {
  let highest = 0;
  for (const points of lists) for (const point of points) highest = Math.max(highest, point.v ?? 0);
  return highest > 0 ? highest : 1;
}

/** A log axis's ticks: 0, then each power of ten up to the first at or above `top`. */
export function powersOfTen(top: number): number[] {
  const ticks = [0, 1];
  while ((ticks.at(-1) ?? 1) < top) ticks.push((ticks.at(-1) ?? 1) * 10);
  return ticks;
}

/**
 * A ratio axis's ticks: each power of ten from the one at or below the smallest value above
 * 0 (but not below `least`) to the one at or above the highest; 1 at least, at most both.
 */
export function decades(lists: Iterable<readonly Point[]>, least = 0.001): number[] {
  let low = Infinity;
  let high = 0;
  for (const points of lists) {
    for (const { v } of points) {
      if (v !== null && v > 0) {
        low = Math.min(low, v);
        high = Math.max(high, v);
      }
    }
  }
  if (high === 0) return [0.1, 1];
  // A hair of slack: Math.log10(1000) may come out a hair under 3.
  const from = Math.floor(Math.log10(Math.max(low, least)) + 1e-9);
  const to = Math.max(Math.ceil(Math.log10(high) - 1e-9), from + 1);
  return Array.from({ length: to - from + 1 }, (_, i) => Number((10 ** (from + i)).toPrecision(1)));
}

/**
 * The ticks (ascending) whose labels can be read: from the bottom up, each kept only if
 * it sits at least `gap` px above the last one kept. On a log axis 0 and 1 sit close.
 */
export function spaced(ticks: readonly number[], yOf: (tick: number) => number, gap: number) {
  const kept: number[] = [];
  for (const tick of ticks) {
    const below = kept.at(-1);
    if (below === undefined || yOf(below) - yOf(tick) >= gap) kept.push(tick);
  }
  return kept;
}

/** Whether labels at these heights (px) are at least `gap` apart, each from every other. */
export function apart(ys: readonly number[], gap: number): boolean {
  const sorted = [...ys].sort((a, b) => a - b);
  return sorted.every((y, i) => i === 0 || y - (sorted[i - 1] ?? 0) >= gap);
}

/** The points with a value but none beside them: a line through one point draws nothing. */
export function lonely(points: readonly Point[]): Point[] {
  return points.filter(
    (point, i) =>
      point.v !== null &&
      (points[i - 1]?.v ?? null) === null &&
      (points[i + 1]?.v ?? null) === null,
  );
}

/** The last point that has a value, if any. */
export function last(points: readonly Point[]): Point | undefined {
  return points.findLast((point) => point.v !== null);
}

/** The value at time `t`, or null. */
export function valueAt(points: readonly Point[], t: number): number | null {
  return points.find((point) => point.t === t)?.v ?? null;
}
