/** The Overview's charts from /api/scores' bins (ADR 0051, 0064). */
import type { components } from "@/api/schema";
import { colorOf, inOrder } from "@/charts/colors";
import { withGaps, type Point } from "@/charts/geometry";
import type { Reference, Series } from "@/charts/time-chart";

export type Scores = components["schemas"]["Scores"];
type Bin = components["schemas"]["ScoreBin"];

const HOUR = 3_600_000;

/** The spans the Overview offers, up to the newest minute the detector scored. */
export const RANGES = [
  { label: "1 hour", ms: HOUR },
  { label: "6 hours", ms: 6 * HOUR },
  { label: "24 hours", ms: 24 * HOUR },
  { label: "7 days", ms: 7 * 24 * HOUR }, // the longest the API answers
] as const;

/**
 * What to ask /api/scores for: `rangeMs` up to `end`, the newest scored minute's end. The
 * times are the logs' own, so a replayed day is that day, not today (ADR 0051).
 */
export function spanTo(end: string, rangeMs: number): { since: string; until: string } {
  const until = Date.parse(end);
  return { since: new Date(until - rangeMs).toISOString(), until: new Date(until).toISOString() };
}

/** A service's name on the charts: the shop's without "shop-". */
export function shortName(service: string): string {
  return service.replace(/^shop-/, "");
}

/** The services the bins have, in colour order. */
export function servicesOf(scores: Scores): string[] {
  return inOrder(scores.items.map((b) => b.service));
}

/** The span asked for, in epoch milliseconds. */
export function domainOf(scores: Scores): [number, number] {
  return [Date.parse(scores.since), Date.parse(scores.until)];
}

function points(scores: Scores, service: string, pick: (b: Bin) => number): Point[] {
  const bins = scores.items.filter((b) => b.service === service);
  return withGaps(
    bins.map((b) => ({ t: Date.parse(b.start_at), v: pick(b) })),
    scores.step_s * 1000,
  );
}

/** One service's score (each bin's highest) and the threshold it alerts above. */
export function scoreChart(
  scores: Scores,
  service: string,
): { series: Series[]; reference: Reference } {
  return {
    series: [
      {
        id: service,
        name: "Score",
        color: colorOf(service, servicesOf(scores)),
        points: points(scores, service, (b) => b.score),
      },
    ],
    reference: { name: "Threshold", points: points(scores, service, (b) => b.threshold) },
  };
}

/** Every service's log lines a minute: each bin's lines over its minutes. */
export function volumeChart(scores: Scores): Series[] {
  const all = servicesOf(scores);
  const minutes = scores.step_s / 60;
  return all.map((service) => ({
    id: service,
    name: shortName(service),
    color: colorOf(service, all),
    points: points(scores, service, (b) => b.lines / minutes),
  }));
}
