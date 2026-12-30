import type { At, Line, Recording, Schemas } from "@/replay/recording";
import { at, health, incident, logLine, template } from "./data";

/**
 * A made-up recording for the replay's tests (ADR 0111): ten minutes from `at(0)`, with a
 * database outage from minute 2 to 3. The platform shows the fault 2 s after its start and the
 * incident at minute 3.5, which closes at minute 8.
 */
export const FAULT = 40;
export const FOUND = incident(1, { severity: "critical", started_at: at(2), opened_at: at(3.4) });
const OPEN = { ...FOUND, status: "open", resolved_at: null } as const;

export function fault(fields: Partial<Schemas["Fault"]> = {}): Schemas["Fault"] {
  return {
    id: FAULT,
    scenario: "db_outage",
    target: "orders-db",
    params: {},
    duration_s: 60,
    requested_at: at(1.99),
    started_at: at(2),
    planned_end: at(3),
    ended_at: null,
    status: "running",
    error: null,
    campaign_id: null,
    started_by: "viewer",
    ...fields,
  };
}

export function faultDetail(fields: Partial<Schemas["FaultDetail"]> = {}): Schemas["FaultDetail"] {
  return {
    ...fault(),
    until: null,
    incidents: [],
    first_detected_at: null,
    first_joined_at: null,
    time_to_detect_s: null,
    judged_until: at(2),
    judged_minutes: 0,
    verdict: "watching",
    checked_at: at(2),
    ...fields,
  };
}

export function anomaly(
  n: number,
  minute: number,
  fields: Partial<Schemas["Anomaly"]> = {},
): Schemas["Anomaly"] {
  return {
    anomaly_id: `a${n}`,
    kind: "window",
    detected_at: at(minute + 1.3),
    start_at: at(minute),
    end_at: at(minute + 1),
    services: ["shop-orders"],
    trace_id: null,
    score: 60,
    threshold: 4,
    lines: 100,
    errors: 20,
    keys: null,
    unseen: [],
    model: "shop_windows",
    model_version: 4,
    ...fields,
  };
}

export function detail(fields: Partial<Schemas["IncidentDetail"]> = {}): Schemas["IncidentDetail"] {
  return {
    ...FOUND,
    unseen: [],
    sample_traces: [],
    timeline: [{ kind: "opened", severity: "critical", at: at(3.4), notification: "sent" }],
    anomalies: [],
    templates: [],
    sample_logs: [],
    error_logs: [],
    faults: [],
    ...fields,
  };
}

export function bin(minute: number, service: string, score = 0.5): Schemas["ScoreBin"] {
  return {
    start_at: at(minute),
    service,
    score,
    threshold: 4,
    alert: score >= 4,
    lines: 100,
    errors: 0,
  };
}

/** A line as the feed sent it, a second after it was written. */
export function heard(n: number, fields: Partial<Line> = {}): At<Line> {
  const line = { ...logLine(n), template: "request <*> completed", stream: "stdout", ...fields };
  return [new Date(Date.parse(line.time) + 1_000).toISOString(), line];
}

const SERVICES = ["shop-storefront", "shop-orders"];
const minutes = Array.from({ length: 70 }, (_, i) => i - 60);
const SCENARIO: Schemas["Scenario"] = {
  name: "db_outage",
  target: "orders-db",
  description: "shop-orders loses its database",
  duration_s: 60,
  params: {},
};
const DRIFT: Schemas["ScoreDrift"] = { since: at(-10_080), until: at(0), step_s: 3_600, items: [] };
const LONG: Schemas["Scores"] = { since: at(-1_440), until: at(0), step_s: 240, items: [] };

export function recording(fields: Partial<Recording> = {}): Recording {
  const catalog = (until: number, length: number) => ({
    since: at(until - length),
    until: at(until),
    items: [template(1), template(2)],
    next: null,
  });
  const start = at(0);
  return {
    start,
    end: at(10),
    fault: FAULT,
    tables: {
      scores: minutes.flatMap((minute) =>
        SERVICES.map((service) => {
          const score = minute === 2 ? 60 : 0.5;
          return [at(Math.max(0, minute + 1.3)), bin(minute, service, score)] as const;
        }),
      ),
      anomalies: [
        [at(0), anomaly(1, -30)],
        [at(3.3), anomaly(2, 2)],
        [at(3.3), anomaly(3, 2, { kind: "trace", services: ["shop-orders", "shop-storefront"] })],
      ],
      incidents: [
        [start, incident(3)],
        [start, incident(2, { severity: "major", services: ["shop-orders"] })],
        [at(3.5), OPEN],
        [at(8), FOUND],
      ],
      incident: [
        [start, detail(incident(3))],
        [start, detail(incident(2))],
        [at(3.5), detail(OPEN)],
        [at(8), detail()],
      ],
      faults: [
        [start, fault({ id: 39, scenario: "error_spike", status: "ended" })],
        [at(2 + 2 / 60), fault()],
        [at(3.02), fault({ status: "ended", ended_at: at(3) })],
      ],
      fault: [
        [start, faultDetail({ id: 39 })],
        [at(2 + 2 / 60), faultDetail()],
        [
          at(3.5),
          faultDetail({
            status: "ended",
            ended_at: at(3),
            until: at(5),
            verdict: "detected",
            time_to_detect_s: 84,
            first_detected_at: at(3.3),
            first_joined_at: at(3.4),
            incidents: [
              {
                incident_id: FOUND.incident_id,
                status: "open",
                severity: "critical",
                signals: 2,
                first_detected_at: at(3.3),
                first_joined_at: at(3.4),
              },
            ],
          }),
        ],
      ],
    },
    answers: {
      health: [
        [start, health()],
        [at(1.3), health({ minute: { start_at: at(1), end_at: at(2), scored_at: at(2.2) } })],
      ],
      scenarios: [
        [start, { items: [SCENARIO], next_start_at: null, demo_every_s: 600 }],
        [at(2.1), { items: [SCENARIO], next_start_at: at(12), demo_every_s: 600 }],
      ],
      templates: [[start, catalog(0, 1_440)]],
      "templates 3600000": [[start, catalog(0, 60)]],
      models: [[start, { items: [] }]],
      "model-events": [[start, { items: [], next: null }]],
      retrainings: [[start, { items: [], next: null, waiting: null }]],
      drift: [[start, DRIFT]],
      "scores 86400000": [[start, LONG]],
    },
    // One line a second, from a minute before; every tenth of shop-orders, an error in minute 2.
    lines: Array.from({ length: 660 }, (_, i) => i - 60).map((second) =>
      heard(
        second,
        second % 10 === 0
          ? {
              service: "shop-orders",
              severity: second >= 120 && second < 180 ? "error" : "info",
              trace_id: `trace-${second}`,
              attributes: { route: "/orders", status_code: 201 },
            }
          : {},
      ),
    ),
    ...fields,
  };
}
