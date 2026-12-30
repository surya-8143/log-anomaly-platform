/**
 * The Models page's data (PLAN 7.2, ADR 0053, 0067): what MLflow's registry holds and which
 * version the detector runs; how a challenger compares with its champion; how the models were
 * trained anew (ADR 0108); what the detector did with its models; and the drift chart, each
 * service's scores against its alert line.
 */
import type { components } from "@/api/schema";
import { colorOf, inOrder } from "@/charts/colors";
import { withGaps } from "@/charts/geometry";
import type { Level } from "@/components/status";
import type { Reference, Series } from "@/charts/time-chart";
import { shortName } from "./overview-data";

export type Model = components["schemas"]["RegisteredModel"];
export type Version = components["schemas"]["ModelVersion"];
export type ModelEvent = components["schemas"]["ModelEvent"];
export type Retraining = components["schemas"]["Retraining"];
export type RetrainingPage = components["schemas"]["RetrainingPage"];
export type RetrainingRequest = components["schemas"]["RetrainingRequest"];
export type Drift = components["schemas"]["ScoreDrift"];
export type SpreadBin = components["schemas"]["SpreadBin"];

export const EVENTS_PAGE = 20; // the models' events a page asks for
export const RUNS_PAGE = 10; // the retrainings a page asks for: ten weeks of them

// ------------------------------------------------------------------ versions
/** The evaluation's tags that logad writes, in the order a reader compares them. */
const METRICS: Record<string, string> = {
  val_f1: "F1, validation",
  test_f1: "F1, test",
  val_average_precision: "Average precision, validation",
  test_average_precision: "Average precision, test",
  dev_faults_caught: "Chaos faults caught, dev set",
};

/** The metrics any of a model's versions has: logad's in their order, then any other by name. */
export function metricsOf(model: Model): string[] {
  const all = new Set(model.versions.flatMap((v) => Object.keys(v.metrics)));
  const known = Object.keys(METRICS).filter((key) => all.has(key));
  const others = [...all].filter((key) => !(key in METRICS)).sort();
  return [...known, ...others];
}

/** A metric's name for people. */
export function metricName(key: string): string {
  return METRICS[key] ?? key.replaceAll("_", " ");
}

/** A version's name: its title tag, else its number. */
export function titleOf(version: Version): string {
  return version.tags["title"] ?? `Version ${version.version}`;
}

/** Its alert thresholds: one for the model (`threshold`), or one a service (`threshold.<service>`). */
export function thresholdsOf(version: Version): { service: string | null; value: string }[] {
  const one = version.tags["threshold"];
  if (one !== undefined) return [{ service: null, value: one }];
  const each = Object.entries(version.tags)
    .filter(([key]) => key.startsWith("threshold."))
    .map(([key, value]) => ({ service: key.slice("threshold.".length), value }));
  const order = inOrder(each.map((t) => t.service));
  return each.sort((a, b) => order.indexOf(a.service) - order.indexOf(b.service));
}

/** The span of the data it was trained on (the `baseline` tag: "<since> to <until>"), if known. */
export function baselineOf(version: Version): { since: number; until: number } | null {
  const [since, until, ...rest] = (version.tags["baseline"] ?? "").split(" to ");
  if (since === undefined || until === undefined || rest.length > 0) return null;
  const span = { since: Date.parse(since), until: Date.parse(until) };
  return Number.isNaN(span.since) || Number.isNaN(span.until) ? null : span;
}

/** The tags the versions table does not already show, for a version's details. */
export function otherTags(version: Version): [string, string][] {
  return Object.entries(version.tags)
    .filter(([key]) => key !== "title" && key !== "threshold" && !key.startsWith("threshold."))
    .sort(([a], [b]) => a.localeCompare(b));
}

/** The version an alias points at, if any. */
export function versionOf(model: Model, alias: string): Version | undefined {
  const number = model.aliases[alias];
  return model.versions.find((v) => v.version === number);
}

// ------------------------------------------------------------------ running
/** What the detector runs, against what the champion alias says it should. */
export function runningState(model: Model): { level: Level | null; label: string } {
  const { running, champion } = model;
  // The detector's events say what it ran (ADR 0046); none: never, or before it kept them.
  if (running === null) return { level: null, label: "No record of the detector running it" };
  if (running.version === null) {
    return { level: "warning", label: "The detector runs a copy from a folder, not the registry" };
  }
  if (champion === null) {
    return { level: "warning", label: `The detector runs v${running.version}; no champion` };
  }
  if (running.version === champion) {
    return { level: "good", label: `The detector runs the champion, v${champion}` };
  }
  return {
    level: "warning",
    label: `The detector runs v${running.version}, not the champion v${champion}`,
  };
}

/** How the detector came to run what it runs. */
export function tookWords(took: NonNullable<Model["running"]>["took"]): string {
  return { loaded: "loaded at start", cached: "from its cache at start", swapped: "swapped in" }[
    took
  ];
}

// ------------------------------------------------------------------ champion and challenger
export interface Comparison {
  champion: Version;
  challenger: Version;
  rows: {
    key: string;
    name: string;
    champion: string | null;
    challenger: string | null;
    difference: number | null; // the challenger's less the champion's; null: not two numbers
  }[];
}

function number(text: string | undefined): number | null {
  if (text === undefined || text.trim() === "") return null;
  const n = Number(text);
  return Number.isFinite(n) ? n : null;
}

/** The champion's and the challenger's metrics side by side, if the model has both. */
export function comparison(model: Model): Comparison | null {
  const champion = versionOf(model, "champion");
  const challenger = versionOf(model, "challenger");
  if (champion === undefined || challenger === undefined || champion === challenger) return null;
  const rows = metricsOf(model).map((key) => {
    const a = number(champion.metrics[key]);
    const b = number(challenger.metrics[key]);
    return {
      key,
      name: metricName(key),
      champion: champion.metrics[key] ?? null,
      challenger: challenger.metrics[key] ?? null,
      difference: a === null || b === null ? null : b - a,
    };
  });
  return { champion, challenger, rows };
}

const SIGNED = new Intl.NumberFormat("en-US", {
  maximumFractionDigits: 4,
  signDisplay: "exceptZero",
});

/** A difference as the table writes it: "+0.0629", "−0.0662", "0". */
export function differenceWritten(difference: number): string {
  return SIGNED.format(difference).replace("-", "−");
}

// ------------------------------------------------------------------ what happened to them
function named(version: number | null): string {
  return version === null ? "a copy from a folder" : `v${version}`;
}

/**
 * An event in words: "Loaded v2 at start", "Swapped v1 for v2". The detector's own (ADR 0046),
 * then the way of a new version: its exam, its trial and what came of it (ADR 0106).
 */
export function eventWords(event: ModelEvent): string {
  switch (event.kind) {
    case "loaded":
      return `Loaded ${named(event.version)} at start`;
    case "cached":
      return `Took ${named(event.version)} from its cache at start`;
    case "swapped":
      return `Swapped ${named(event.previous)} for ${named(event.version)}`;
    case "refused":
      return `Refused ${named(event.version)}`;
    case "passed":
      return `New: ${named(event.version)} beat the champion in its exam`;
    case "rejected":
      return `New: ${named(event.version)} did not pass its exam`;
    case "shadow":
      return `Put ${named(event.version)} on trial, alerting nobody`;
    case "promoted":
      return `Made ${named(event.version)} the champion`;
    case "dropped":
      return `Dropped ${named(event.version)}`;
  }
}

// ------------------------------------------------------------------ retraining
/** The run at work now, if any. */
export function atWork(page: RetrainingPage | undefined): Retraining | undefined {
  return page?.items.find((run) => run.status === "running");
}

/** How often the page asks for the runs again: often while one is asked for or at work. */
export function runsEvery(newest: RetrainingPage | undefined): number {
  const busy = newest !== undefined && (newest.waiting !== null || atWork(newest) !== undefined);
  return busy ? 5_000 : 30_000;
}

/** Who a run was asked for by. */
export function askedByWords(by: Retraining["asked_by"]): string {
  return { schedule: "The weekly timetable", admin: "The admin, here", hand: "By hand" }[by];
}

export interface CameOfIt {
  level: Level | null; // null: no state, good or bad
  label: string;
  why: string | null;
}

/** What came of a run: a line for each model it trained, or one for why it trained none. */
export function retrainingState(run: Retraining): CameOfIt[] {
  switch (run.status) {
    case "running":
      return [{ level: null, label: "At work", why: null }];
    case "nothing":
      return [{ level: null, label: "Trained nothing: too little to learn from", why: run.detail }];
    case "failed":
      return [{ level: "serious", label: "Failed", why: run.detail }];
    case "trained":
      return run.results.map((result) => {
        const version = result.version === null ? "a new version" : `v${result.version}`;
        const champion =
          result.champion_version === null ? "the champion" : `v${result.champion_version}`;
        return {
          level: result.passed ? "good" : null,
          label: result.passed
            ? `${result.model}: ${version} beat ${champion} and went on trial`
            : `${result.model}: ${version} did not beat ${champion}`,
          why: result.why,
        };
      });
  }
}

// ------------------------------------------------------------------ drift
const DAY = 24 * 3_600_000;

/** The spans the drift chart offers, up to the newest scored minute. */
export const DRIFT_RANGES = [
  { label: "24 hours", ms: DAY },
  { label: "7 days", ms: 7 * DAY }, // the API's own, unless asked
  { label: "30 days", ms: 30 * DAY },
  { label: "90 days", ms: 90 * DAY }, // the longest it answers
] as const;
export const DRIFT_DEFAULT = 7 * DAY;

/** The reader's offset from UTC in minutes, now (330 in India), so bins start on its hours. */
export function offsetMinutes(now = new Date()): number {
  return -now.getTimezoneOffset();
}

/** The services the bins have, in colour order. */
export function driftServices(drift: Drift): string[] {
  return inOrder(drift.items.map((b) => b.service));
}

/** One line a service of a statistic of its bins (null where none was counted). */
export function driftSeries(drift: Drift, pick: (bin: SpreadBin) => number | null): Series[] {
  const all = driftServices(drift);
  return all.map((service) => ({
    id: service,
    name: shortName(service),
    color: colorOf(service, all),
    points: withGaps(
      drift.items
        .filter((b) => b.service === service)
        .map((b) => ({ t: Date.parse(b.start_at), v: pick(b) })),
      drift.step_s * 1000,
    ),
  }));
}

/** The alert line, 1 in every bin: a share of a threshold alerts at 1. */
export function alertLine(drift: Drift): Reference {
  const starts = [...new Set(drift.items.map((b) => Date.parse(b.start_at)))].sort((a, b) => a - b);
  return { name: "Alert line", points: starts.map((t) => ({ t, v: 1 })) };
}

export interface DriftTotal {
  service: string;
  minutes: number; // counted: outside every chaos fault's span
  leftOut: number;
  alerts: number; // counted minutes at or above the line: false alarms, or a problem chaos did not cause
  highest: number | null;
}

/** Each service's totals over the span, in colour order. */
export function driftTotals(drift: Drift): DriftTotal[] {
  return driftServices(drift).map((service) => {
    const bins = drift.items.filter((b) => b.service === service);
    const highs = bins.flatMap((b) => (b.highest === null ? [] : [b.highest]));
    return {
      service,
      minutes: bins.reduce((sum, b) => sum + b.minutes, 0),
      leftOut: bins.reduce((sum, b) => sum + b.left_out, 0),
      alerts: bins.reduce((sum, b) => sum + b.alerts, 0),
      highest: highs.length === 0 ? null : Math.max(...highs),
    };
  });
}
