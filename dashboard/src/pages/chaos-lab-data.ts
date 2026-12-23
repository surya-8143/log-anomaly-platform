/**
 * The Chaos Lab's data (PLAN 7.2, ADR 0068): the scenarios and whether one may start now,
 * the watched fault in the address, its stopwatch and verdict, and its timeline: the fault,
 * how far the detector has judged, each service's anomalies, and the incidents that took a
 * sign of it.
 *
 * Whether an anomaly is a sign of the fault is the API's to say (ADR 0043's rule, in SQL):
 * the page draws every anomaly from a minute before the injection (to 3 minutes after the
 * fault's span, once it is healed), and names only the
 * incidents the API names.
 */
import type { Anomaly as LiveAnomaly } from "contracts";
import type { components } from "@/api/schema";
import { colorOf, inOrder } from "@/charts/colors";
import { clock, duration, moment, precise, span, value } from "@/charts/format";
import type { Lane, TimelineItem } from "@/charts/timeline";
import type { Level } from "@/components/status";
import { faultItems, startedBy } from "./incidents-data";
import { shortName } from "./overview-data";

export type Scenario = components["schemas"]["Scenario"];
export type Scenarios = components["schemas"]["Scenarios"];
export type Fault = components["schemas"]["Fault"];
export type FaultDetail = components["schemas"]["FaultDetail"];
export type TookIt = components["schemas"]["TookIt"];
export type Verdict = FaultDetail["verdict"];
type RestAnomaly = components["schemas"]["Anomaly"];

export const RECENT = 10; // faults the list shows
export const MAX_SIGNS = 200; // anomalies read since the injection (the API's most)
export const MAX_LIVE = 500; // anomalies kept from the live feed
export const SIGNS_BEFORE_MS = 60_000; // the timeline starts this long before the injection
export const SIGNS_AFTER_MS = 180_000; // and ends this long after a healed fault's span
export const WATCH_EVERY_MS = 4_000; // the fault is read again this often while it is watched

const INK = "var(--muted-foreground)";

// ------------------------------------------------------------------ the scenarios
const TITLES: Record<string, string> = {
  db_outage: "Database outage",
  db_latency: "Slow database",
  payments_crash: "Payments crash",
  error_spike: "Error spike",
  memory_leak: "Memory leak",
  slow_payments: "Slow payments",
};

/** A scenario's name for people: its own for chaos-controller's six, else its code name. */
export function titleOf(scenario: string): string {
  const known = TITLES[scenario];
  if (known !== undefined) return known;
  const words = scenario.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The newest fault still starting or in place: chaos-controller runs one at a time. */
export function inPlace(faults: readonly Fault[]): Fault | null {
  return faults.find((f) => f.status === "starting" || f.status === "running") ?? null;
}

/**
 * Why no scenario can be started now, or null when one can: a fault is in place, or the
 * demo started one less than `demo_every_s` ago. `now` is the page's clock.
 */
export function startBlocked(
  scenarios: Scenarios | undefined,
  faults: readonly Fault[],
  now: number,
): string | null {
  const running = inPlace(faults);
  if (running !== null) {
    return `Fault ${running.id} (${titleOf(running.scenario)}) is in place: chaos-controller runs one fault at a time.`;
  }
  if (scenarios?.next_start_at == null) return null;
  const wait = Date.parse(scenarios.next_start_at) - now;
  if (wait <= 0) return null;
  const every = duration(scenarios.demo_every_s * 1_000);
  return `The demo starts one fault every ${every}: the next one in ${duration(Math.ceil(wait / 1_000) * 1_000)}.`;
}

// ------------------------------------------------------------------ the watched fault
/** The watched fault's ID, from the address (`?fault=12`); null when none or not an ID. */
export function faultParam(params: URLSearchParams): number | null {
  const raw = params.get("fault");
  if (raw === null || !/^[1-9]\d{0,14}$/.test(raw)) return null;
  return Number(raw);
}

/** How often the watched fault is read again: while it starts, is in place or is watched. */
export function pollEvery(detail: FaultDetail | undefined): number | false {
  if (detail === undefined) return false;
  const settling = detail.verdict === "starting" || detail.verdict === "watching";
  const live = detail.status === "starting" || detail.status === "running";
  return settling || live ? WATCH_EVERY_MS : false;
}

/**
 * How far the API's clock is ahead of the page's, in ms: when it answered, less when the
 * answer came. The stopwatch counts by the API's clock, as the fault's times are.
 */
export function clockOffset(checkedAt: string, receivedAt: number): number {
  return Date.parse(checkedAt) - receivedAt;
}

export type Stopwatch =
  | { state: "waiting" } // not injected yet
  | { state: "running"; since: number } // counting from the injection
  | { state: "stopped"; ms: number } // at the time to detect
  | { state: "none"; why: string }; // it will not stop: missed, not judged, never injected

/** The stopwatch: from the injection, until an incident takes a sign of the fault. */
export function stopwatchOf(detail: FaultDetail): Stopwatch {
  if (detail.verdict === "failed") return { state: "none", why: "never injected" };
  if (detail.verdict === "starting" || detail.started_at === null) return { state: "waiting" };
  if (detail.verdict === "detected" && detail.time_to_detect_s !== null) {
    return { state: "stopped", ms: detail.time_to_detect_s * 1_000 };
  }
  if (detail.verdict === "missed") return { state: "none", why: "not detected" };
  if (detail.verdict === "unjudged") return { state: "none", why: "not judged" };
  return { state: "running", since: Date.parse(detail.started_at) };
}

/** The running stopwatch's reading: `now` on the page's clock, moved to the API's. */
export function elapsed(since: number, now: number, offset: number): number {
  return Math.max(0, now + offset - since);
}

export const VERDICTS: Record<Verdict, { label: string; level: Level | null }> = {
  starting: { label: "Starting", level: null },
  watching: { label: "Watching", level: null },
  detected: { label: "Detected", level: "good" },
  missed: { label: "Missed", level: "critical" },
  unjudged: { label: "Not judged", level: "warning" },
  failed: { label: "Not injected", level: "serious" },
};

/** The later of two times, either of which may be missing. */
export function later(a: string | null, b: string | null): string | null {
  if (a === null) return b;
  if (b === null) return a;
  return Date.parse(b) > Date.parse(a) ? b : a;
}

/** What the verdict means for this fault, in a sentence or two. */
export function verdictWords(detail: FaultDetail, judgedUntil: string | null): string {
  const judged =
    judgedUntil === null
      ? "The detector has not scored a minute yet."
      : `The detector has judged the lines up to ${clock(new Date(judgedUntil))}.`;
  switch (detail.verdict) {
    case "starting":
      return "chaos-controller is injecting it.";
    case "failed":
      return `chaos-controller could not inject it${detail.error === null ? "." : `: ${detail.error}`}`;
    case "detected": {
      const first = detail.incidents[0];
      const who = first === undefined ? "An incident" : `Incident ${first.incident_id.slice(0, 8)}`;
      const after =
        detail.time_to_detect_s === null
          ? ""
          : ` ${duration(detail.time_to_detect_s * 1_000)} after the injection`;
      return `${who} took its first sign${after}.`;
    }
    case "missed":
      return "No incident took a sign of it, though the detector scored its minutes and has judged a whole minute past its span.";
    case "unjudged":
      return "The detector scored none of its minutes: it was not running then, so whether the platform would have noticed is not known.";
    case "watching":
      if (detail.until === null) {
        return `In place. The detector scores each minute once it is over, and the correlator opens an incident from its anomalies. ${judged}`;
      }
      return `Healed. Its signs still count until ${clock(new Date(detail.until))}, 2 minutes after. ${judged}`;
  }
}

/** How long a fault was in place, as the recent faults' list writes it. */
export function lasted(fault: Fault): string {
  if (fault.started_at === null) return "Never injected";
  if (fault.ended_at === null) return "In place";
  return duration(Date.parse(fault.ended_at) - Date.parse(fault.started_at));
}

/** A fault's row folded into a line, for a narrow table: when, how long, its status, by whom. */
export function foldedOf(fault: Fault): string {
  const length =
    fault.started_at === null
      ? "never injected"
      : fault.ended_at === null
        ? "in place now"
        : `in place for ${lasted(fault)}`;
  return `${moment(new Date(fault.requested_at))}, ${length}; ${fault.status}, by ${startedBy(fault)}`;
}

// ------------------------------------------------------------------ its signs
/** An anomaly the timeline draws: from the API's list, or from the live feed. */
export interface Sign {
  id: string;
  kind: "window" | "trace";
  start: number;
  end: number;
  detectedAt: number;
  services: readonly string[];
  traceId: string | null;
  score: number | null;
  threshold: number | null;
  lines: number;
  errors: number;
}

export function signOf(anomaly: RestAnomaly): Sign {
  return {
    id: anomaly.anomaly_id,
    kind: anomaly.kind,
    start: Date.parse(anomaly.start_at),
    end: Date.parse(anomaly.end_at),
    detectedAt: Date.parse(anomaly.detected_at),
    services: anomaly.services,
    traceId: anomaly.trace_id,
    score: anomaly.score,
    threshold: anomaly.threshold,
    lines: anomaly.lines,
    errors: anomaly.errors,
  };
}

export function liveSignOf(anomaly: LiveAnomaly): Sign {
  return {
    id: anomaly.anomaly_id,
    kind: anomaly.kind,
    start: Date.parse(anomaly.start),
    end: Date.parse(anomaly.end),
    detectedAt: Date.parse(anomaly.detected_at),
    services: anomaly.services,
    traceId: anomaly.trace_id,
    score: anomaly.score,
    threshold: anomaly.threshold,
    lines: anomaly.lines,
    errors: anomaly.errors,
  };
}

/** The live feed's anomalies, with a new one: the newest MAX_LIVE. */
export function keepLive(kept: readonly Sign[], sign: Sign): Sign[] {
  const others = kept.filter((s) => s.id !== sign.id);
  return [...others, sign].slice(-MAX_LIVE);
}

/** The stretch of the lines' time the timeline shows, in epoch ms; `until` null: still open. */
export interface Stretch {
  since: number;
  until: number | null;
}

/**
 * From a minute before the injection to 3 minutes after the span ends, so that a past
 * fault is not drawn among the hours after it; open while the fault is in place. Null
 * before the injection.
 */
export function stretchOf(detail: FaultDetail): Stretch | null {
  if (detail.started_at === null) return null;
  return {
    since: Date.parse(detail.started_at) - SIGNS_BEFORE_MS,
    until: detail.until === null ? null : Date.parse(detail.until) + SIGNS_AFTER_MS,
  };
}

/** The stretch, as the timeline's description says it. */
export function stretchWords(stretch: Stretch): string {
  return stretch.until === null
    ? "since a minute before the injection"
    : "from a minute before the injection to 3 minutes after its span";
}

/** The anomalies that start in the stretch, from both sources, each once, in time order. */
export function signsIn(read: readonly Sign[], live: readonly Sign[], stretch: Stretch): Sign[] {
  const byId = new Map<string, Sign>();
  for (const sign of [...read, ...live]) {
    const inside =
      sign.start >= stretch.since && (stretch.until === null || sign.start <= stretch.until);
    if (inside) byId.set(sign.id, sign);
  }
  return [...byId.values()].sort((a, b) => a.start - b.start || a.id.localeCompare(b.id));
}

function signItem(sign: Sign, service: string, services: readonly string[]): TimelineItem {
  const name = shortName(service);
  const counts = `${value(sign.lines)} lines, ${value(sign.errors)} at error or worse`;
  const found = `Found at ${clock(new Date(sign.detectedAt))}`;
  if (sign.kind === "window") {
    return {
      id: `${sign.id}-${service}`,
      start: sign.start,
      end: sign.end,
      shape: "bar",
      color: colorOf(service, services),
      title: `${name}: an unusual minute`,
      lines: [
        `${clock(new Date(sign.start))}–${clock(new Date(sign.end))}`,
        ...(sign.score === null || sign.threshold === null
          ? []
          : [`Score ${value(sign.score)}, threshold ${value(sign.threshold)}`]),
        counts,
        found,
      ],
    };
  }
  return {
    id: `${sign.id}-${service}`,
    start: sign.start,
    end: sign.start,
    shape: "dot",
    color: colorOf(service, services),
    title: `${name}: an unusual request`,
    lines: [
      `Trace ${sign.traceId?.slice(0, 8) ?? "unknown"}, ${span(sign.end - sign.start)} long`,
      counts,
      found,
    ],
  };
}

/**
 * The watched fault's timeline: the fault (a bar while in place, then the 2 minutes its
 * signs still count); how far the detector has judged (a line from the injection, once it
 * has scored a minute of the span, cut at the stretch's end); each service's anomalies in
 * the stretch (`signs`); and when each incident that took a sign of it took the first
 * (diamonds). Empty before the injection.
 */
export function labLanes(
  detail: FaultDetail,
  signs: readonly Sign[],
  judgedUntil: string | null,
  now: number,
): Lane[] {
  const stretch = stretchOf(detail);
  if (detail.started_at === null || stretch === null) return [];
  const injected = Date.parse(detail.started_at);
  const lanes: Lane[] = [{ id: "fault", name: "Chaos fault", items: faultItems(detail, now) }];
  const judged = judgedUntil === null ? null : Date.parse(judgedUntil);
  lanes.push({
    id: "detector",
    name: "Detector",
    items:
      judged === null || judged <= injected || detail.judged_minutes === 0
        ? []
        : [judgedItem(injected, judged, stretch)],
  });
  const services = inOrder(signs.flatMap((s) => s.services));
  for (const service of services) {
    lanes.push({
      id: `service-${service}`,
      name: shortName(service),
      items: signs
        .filter((s) => s.services.includes(service))
        .map((s) => signItem(s, service, services)),
    });
  }
  lanes.push({
    id: "incidents",
    name: "Incidents",
    items: detail.incidents.map((took) => tookItem(took, injected)),
  });
  return lanes;
}

function judgedItem(injected: number, judged: number, stretch: Stretch): TimelineItem {
  const end = stretch.until === null ? judged : Math.min(judged, stretch.until);
  const past = judged > end;
  return {
    id: "judged",
    start: injected,
    end,
    shape: "line",
    color: INK,
    title: past ? `Judged past ${clock(new Date(end))}` : `Judged up to ${clock(new Date(judged))}`,
    lines: past
      ? [`Every service's minutes are scored up to ${moment(new Date(judged))}`]
      : [
          "Every service's minutes are scored up to here",
          `${duration(judged - injected)} of lines since the injection`,
        ],
  };
}

function tookItem(took: TookIt, injected: number): TimelineItem {
  const at = Date.parse(took.first_joined_at);
  return {
    id: `took-${took.incident_id}`,
    start: at,
    end: at,
    shape: "diamond",
    color: INK,
    title: `Incident ${took.incident_id.slice(0, 8)} took its first sign`,
    lines: [
      precise(new Date(at)),
      `${duration(at - injected)} after the injection`,
      `${took.signals} of its anomalies are signs of the fault`,
      `${took.severity}, ${took.status}`,
    ],
  };
}
