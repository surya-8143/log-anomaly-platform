/**
 * The Incidents pages' data (PLAN 7.2, ADR 0066): the list's filter, in the address; and
 * the detail's ground truth, timeline, services and sample requests.
 */
import type { components } from "@/api/schema";
import { colorOf, inOrder } from "@/charts/colors";
import { clock, duration, precise, span, value } from "@/charts/format";
import type { Lane, TimelineItem } from "@/charts/timeline";
import { shortName } from "./overview-data";

export type Incident = components["schemas"]["Incident"];
export type Detail = components["schemas"]["IncidentDetail"];
export type FaultMatch = components["schemas"]["FaultMatch"];
type Anomaly = components["schemas"]["IncidentAnomaly"];
type LogLine = components["schemas"]["LogLine"];

export const STATUSES = ["open", "resolved"] as const;
export const SEVERITIES = ["minor", "major", "critical"] as const;
export type IncidentStatus = (typeof STATUSES)[number];
export type IncidentSeverity = (typeof SEVERITIES)[number];

export const PAGE = 50; // incidents a page of the list asks for
export const MAX_ANOMALIES = 200; // the detail's first 200 (the API's)

// ------------------------------------------------------------------ the list
export interface IncidentFilter {
  status: IncidentStatus | null; // null: either
  severity: IncidentSeverity | null; // null: any
  service: string | null; // null: any
}

export const ANY: IncidentFilter = { status: null, severity: null, service: null };

function oneOf<T extends string>(values: readonly T[], text: string | null): T | null {
  return values.find((v) => v === text) ?? null;
}

/** The filter from the address (`/incidents?status=open&severity=critical`); unknown words are left out. */
export function filterOf(params: URLSearchParams): IncidentFilter {
  return {
    status: oneOf(STATUSES, params.get("status")),
    severity: oneOf(SEVERITIES, params.get("severity")),
    service: params.get("service") || null,
  };
}

/** The address's part for the filter; what is left out lets everything through. */
export function paramsOf(filter: IncidentFilter): URLSearchParams {
  const params = new URLSearchParams();
  if (filter.status !== null) params.set("status", filter.status);
  if (filter.severity !== null) params.set("severity", filter.severity);
  if (filter.service !== null) params.set("service", filter.service);
  return params;
}

/** What /api/incidents is asked for: a page, after `cursor` if given. */
export function queryOf(filter: IncidentFilter, cursor: string | null) {
  return {
    limit: PAGE,
    ...(filter.status === null ? {} : { status: filter.status }),
    ...(filter.severity === null ? {} : { severity: filter.severity }),
    ...(filter.service === null ? {} : { service: filter.service }),
    ...(cursor === null ? {} : { cursor }),
  };
}

/** How long its lines were unusual: from its start to its last anomaly's end. */
export function unusualFor(incident: Incident): number {
  return Date.parse(incident.last_end_at) - Date.parse(incident.started_at);
}

/** Where "Incidents" goes back to: the list's view the incident was opened from, else the list. */
export function listFrom(state: unknown): string {
  const back = (state as { back?: unknown } | null)?.back;
  return typeof back === "string" && /^\/incidents(\?|$)/.test(back) ? back : "/incidents";
}

// ------------------------------------------------------------------ the ground truth
/** Who started a fault: the admin or the demo through the API, a campaign, or neither. */
export function startedBy(fault: Pick<FaultMatch, "started_by" | "campaign_id">): string {
  if (fault.started_by === "admin") return "the admin";
  if (fault.started_by === "viewer") return "the demo";
  if (fault.campaign_id !== null) return `campaign ${fault.campaign_id}`;
  return "chaos-controller's own API";
}

/**
 * From the fault's injection to the incident taking its first sign (ADR 0043's time to
 * detect, as this incident saw it). Below zero, two clocks disagree.
 */
export function detectedAfter(fault: FaultMatch): number | null {
  return fault.started_at === null
    ? null
    : Date.parse(fault.first_joined_at) - Date.parse(fault.started_at);
}

// ------------------------------------------------------------------ the timeline
const NEUTRAL = "var(--chart-reference)";
const INK = "var(--muted-foreground)";

const NOTIFIED: Record<string, string> = {
  sent: "Discord was told",
  expired: "Discord was not told: over an hour late",
  rejected: "Discord refused the message",
};

/** Whether Discord was told of an event (ADR 0042). */
export function notified(notification: string | null): string {
  return notification === null ? "Discord not told yet" : (NOTIFIED[notification] ?? notification);
}

/** The services, as the timeline's lanes go: the incident's in the order they alerted, then any other an anomaly names. */
export function lanesOrder(detail: Detail): string[] {
  const others = detail.anomalies
    .flatMap((a) => a.services)
    .filter((s) => !detail.services.includes(s));
  return [...new Set([...detail.services, ...inOrder(others)])];
}

/** What a fault's lane is drawn from: an incident's fault, or the one the Chaos Lab watches. */
export type FaultSpan = Pick<
  FaultMatch,
  "id" | "scenario" | "target" | "started_at" | "ended_at" | "until"
>;

/**
 * A fault's span, as a timeline draws it: a bar while it was in place (until `now` if it
 * still is), then a hatched margin until its span ends, 2 minutes after it was healed.
 */
export function faultItems(fault: FaultSpan, now: number): TimelineItem[] {
  if (fault.started_at === null) return [];
  const start = Date.parse(fault.started_at);
  const end = fault.ended_at === null ? now : Date.parse(fault.ended_at);
  const items: TimelineItem[] = [
    {
      id: `fault-${fault.id}`,
      start,
      end,
      shape: "bar",
      color: NEUTRAL,
      title: `Fault ${fault.id}: ${fault.scenario}`,
      lines: [
        `On ${fault.target}`,
        `Injected ${precise(new Date(start))}`,
        fault.ended_at === null
          ? "Still in place"
          : `Healed ${precise(new Date(end))}, after ${duration(end - start)}`,
      ],
    },
  ];
  if (fault.until !== null && fault.ended_at !== null) {
    items.push({
      id: `fault-${fault.id}-after`,
      start: end,
      end: Date.parse(fault.until),
      shape: "margin",
      color: NEUTRAL,
      title: `Fault ${fault.id}: after it was healed`,
      lines: [
        `Its signs may outlast it: anomalies until ${precise(new Date(Date.parse(fault.until)))} still count`,
      ],
    });
  }
  return items;
}

function anomalyItem(anomaly: Anomaly, service: string, services: readonly string[]): TimelineItem {
  const start = Date.parse(anomaly.start_at);
  const end = Date.parse(anomaly.end_at);
  const name = shortName(service);
  const counts = `${value(anomaly.lines)} lines, ${value(anomaly.errors)} at error or worse`;
  const joined = `The incident took it at ${clock(new Date(Date.parse(anomaly.joined_at)))}`;
  if (anomaly.kind === "window") {
    return {
      id: `${anomaly.anomaly_id}-${service}`,
      start,
      end,
      shape: "bar",
      color: colorOf(service, services),
      title: `${name}: an unusual minute`,
      lines: [
        `${clock(new Date(start))}–${clock(new Date(end))}`,
        ...(anomaly.score === null || anomaly.threshold === null
          ? []
          : [`Score ${value(anomaly.score)}, threshold ${value(anomaly.threshold)}`]),
        counts,
        joined,
      ],
    };
  }
  return {
    id: `${anomaly.anomaly_id}-${service}`,
    start,
    end: start,
    shape: "dot",
    color: colorOf(service, services),
    title: `${name}: an unusual request`,
    lines: [
      `Trace ${anomaly.trace_id?.slice(0, 8) ?? "unknown"}, ${span(end - start)} long`,
      counts,
      joined,
    ],
  };
}

function incidentItems(detail: Detail, now: number): TimelineItem[] {
  const opened = Date.parse(detail.opened_at);
  const resolved = detail.resolved_at === null ? null : Date.parse(detail.resolved_at);
  return [
    {
      id: "open",
      start: opened,
      end: resolved ?? now,
      shape: "line",
      color: INK,
      title: resolved === null ? "Open, still" : "Open",
      lines: [
        `Opened ${precise(new Date(opened))}`,
        resolved === null
          ? "Not resolved yet"
          : `Resolved ${precise(new Date(resolved))}, after ${duration(resolved - opened)}`,
      ],
    },
    ...detail.timeline.map((event, i) => ({
      id: `event-${i}`,
      start: Date.parse(event.at),
      end: Date.parse(event.at),
      shape: "diamond" as const,
      color: INK,
      title: `${event.kind === "opened" ? "Opened" : event.kind === "escalated" ? "Escalated" : "Resolved"}: ${event.severity}`,
      lines: [precise(new Date(Date.parse(event.at))), notified(event.notification)],
    })),
  ];
}

/**
 * The timeline's lanes: the chaos faults that are its ground truth, if any; each service's
 * unusual minutes (bars) and requests (dots); and the incident, open from when it opened
 * until it was resolved (or `now`), with what happened to it (diamonds).
 *
 * Three clocks: the faults by chaos-controller's, the anomalies by their lines' time, the
 * incident by the correlator's. In Compose they are one machine's (ADR 0043).
 */
export function timelineOf(detail: Detail, now: number): Lane[] {
  const services = lanesOrder(detail);
  const lanes: Lane[] = [];
  if (detail.faults.length > 0) {
    lanes.push({
      id: "faults",
      name: "Chaos fault",
      items: detail.faults.flatMap((fault) => faultItems(fault, now)),
    });
  }
  for (const service of services) {
    lanes.push({
      id: `service-${service}`,
      name: shortName(service),
      items: detail.anomalies
        .filter((anomaly) => anomaly.services.includes(service))
        .map((anomaly) => anomalyItem(anomaly, service, services)),
    });
  }
  lanes.push({ id: "incident", name: "Incident", items: incidentItems(detail, now) });
  return lanes;
}

// ------------------------------------------------------------------ the rest of the detail
const SUFFIXES: Record<number, string> = { 1: "st", 2: "nd", 3: "rd" };

/** 1st, 2nd, 3rd, 4th, …, 11th, 12th, 13th, …, 21st. */
export function ordinal(n: number): string {
  const teens = n % 100 >= 11 && n % 100 <= 13;
  return `${n}${teens ? "th" : (SUFFIXES[n % 10] ?? "th")}`;
}

export interface ServiceRow {
  service: string;
  errors: boolean; // its unusual minutes had error lines
  silent: boolean; // a minute it wrote no line was judged unusual
}

/** Its services in the order they alerted, with what each did. */
export function servicesOf(detail: Detail): ServiceRow[] {
  return detail.services.map((service) => ({
    service,
    errors: detail.error_services.includes(service),
    silent: detail.silent_services.includes(service),
  }));
}

export interface SampleRequest {
  traceId: string;
  lines: LogLine[];
}

/** Its sample requests, in the order the incident lists them, each with its lines in its span. */
export function samplesOf(detail: Detail): SampleRequest[] {
  return detail.sample_traces
    .map((traceId) => ({
      traceId,
      lines: detail.sample_logs.filter((line) => line.trace_id === traceId),
    }))
    .filter((sample) => sample.lines.length > 0);
}
