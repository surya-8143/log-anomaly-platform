/** One request's lines in every service it went through (ADR 0017, 0065). */
import { inOrder } from "@/charts/colors";
import { instant, type Line } from "./live-logs-data";

/** A W3C trace ID: 32 hex digits, as the API takes them. */
export function isTraceId(text: string): boolean {
  return /^[0-9a-f]{32}$/.test(text);
}

export interface TraceSummary {
  start: string; // its first line's time
  durationMs: number; // from its first line to its last
  services: string[]; // in colour order
  errors: number; // lines at error or fatal
}

/** What a trace's lines (in time order) add up to, or null for none. */
export function summary(lines: readonly Line[]): TraceSummary | null {
  const first = lines[0];
  const last = lines.at(-1);
  if (first === undefined || last === undefined) return null;
  return {
    start: first.time,
    durationMs: sinceStart(last.time, first.time),
    services: inOrder(lines.map((line) => line.service)),
    errors: lines.filter((line) => line.severity === "error" || line.severity === "fatal").length,
  };
}

/**
 * Where the back link goes, and what it says: the view the trace was opened from, Live
 * Logs or an incident, its address kept; else Live Logs.
 */
export function backTo(state: unknown): { to: string; label: string } {
  const back = (state as { back?: unknown } | null)?.back;
  if (typeof back === "string") {
    if (/^\/logs(\?|$)/.test(back)) return { to: back, label: "Live Logs" };
    if (/^\/incidents\/[^/?#]+$/.test(back)) return { to: back, label: "Incident" };
  }
  return { to: "/logs", label: "Live Logs" };
}

/** Milliseconds from `start` to `time`, to the microsecond. */
export function sinceStart(time: string, start: string): number {
  return (instant(time) - instant(start)) / 1_000;
}
