import type { components } from "@/api/schema";

/** The API's answers for the component tests, typed by its schema (contracts/openapi.json). */
export type Schemas = components["schemas"];

/** 22 Dec 2026, 04:00 UTC: 09:30 on the tests' clock (Asia/Kolkata, vite.config.ts). */
export const T0 = Date.parse("2026-12-22T04:00:00Z");
export const at = (minutes: number) => new Date(T0 + minutes * 60_000).toISOString();

export function incident(
  n: number,
  fields: Partial<Schemas["Incident"]> = {},
): Schemas["Incident"] {
  return {
    incident_id: n.toString(16).padStart(32, "0"),
    status: "resolved",
    severity: "minor",
    started_at: at(-10 * n),
    last_end_at: at(-10 * n + 3),
    detected_at: at(-10 * n + 1),
    opened_at: at(-10 * n + 1),
    resolved_at: at(-10 * n + 6),
    services: ["shop-storefront"],
    silent_services: [],
    error_services: [],
    windows: 2,
    traces: 0,
    ...fields,
  };
}

export function serviceNow(
  service: string,
  fields: Partial<Schemas["ServiceNow"]> = {},
): Schemas["ServiceNow"] {
  return {
    service,
    score: 0.5,
    threshold: 4,
    alert: false,
    lines: 300,
    errors: 0,
    model_version: 3,
    ...fields,
  };
}

export function health(fields: Partial<Schemas["Health"]> = {}): Schemas["Health"] {
  return {
    minute: { start_at: at(0), end_at: at(1), scored_at: at(1.2) },
    services: [
      serviceNow("shop-storefront"),
      serviceNow("shop-orders"),
      serviceNow("shop-payments"),
    ],
    latest_log_at: at(0.9),
    open_incident: null,
    ...fields,
  };
}

export function logLine(n: number, fields: Partial<Schemas["LogLine"]> = {}): Schemas["LogLine"] {
  return {
    time: at(n / 60),
    event_id: `e${n}`,
    service: "shop-storefront",
    severity: "info",
    template_id: 1,
    message: `request ${n} completed`,
    attributes: {},
    trace_id: null,
    span_id: null,
    ...fields,
  };
}

export function template(
  n: number,
  fields: Partial<Schemas["Template"]> = {},
): Schemas["Template"] {
  return {
    template_id: n,
    template: `pattern ${n} <*>`,
    first_seen: at(-1440 + n),
    updated_at: at(-1440 + n),
    lines: 100,
    ...fields,
  };
}

/** A problem (RFC 9457), as the API refuses. */
export function problem(status: number, detail: string): Schemas["Problem"] {
  const titles: Record<number, string> = {
    404: "Not Found",
    429: "Too Many Requests",
    503: "Service Unavailable",
  };
  return { type: "about:blank", title: titles[status] ?? "Error", status, detail, errors: null };
}
