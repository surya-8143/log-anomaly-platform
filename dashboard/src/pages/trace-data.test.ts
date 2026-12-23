import { describe, expect, it } from "vitest";
import type { Line } from "./live-logs-data";
import { backTo, isTraceId, sinceStart, summary } from "./trace-data";

function line(event_id: string, time: string, service: string, severity: string | null): Line {
  return {
    event_id,
    time,
    service,
    severity,
    template_id: 1,
    message: event_id,
    attributes: {},
    trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
    span_id: null,
  };
}

describe("a trace", () => {
  it("is named by 32 hex digits", () => {
    expect(isTraceId("4bf92f3577b34da6a3ce929d0e0e4736")).toBe(true);
    expect(isTraceId("4BF92F3577B34DA6A3CE929D0E0E4736")).toBe(false); // the API's are lowercase
    expect(isTraceId("4bf92f35")).toBe(false);
    expect(isTraceId("4bf92f3577b34da6a3ce929d0e0e4736/../x")).toBe(false);
  });

  it("adds up its lines: when it began, how long it took, its services and errors", () => {
    const lines = [
      line("a", "2026-12-22T22:41:00Z", "shop-storefront", "info"),
      line("b", "2026-12-22T22:41:00.012500Z", "shop-payments", "error"),
      line("c", "2026-12-22T22:41:00.0125Z", "shop-orders", "info"),
      line("d", "2026-12-22T22:41:00.182Z", "shop-storefront", "fatal"),
    ];
    expect(summary(lines)).toEqual({
      start: "2026-12-22T22:41:00Z",
      durationMs: 182,
      services: ["shop-storefront", "shop-orders", "shop-payments"],
      errors: 2,
    });
    expect(summary([])).toBeNull();
  });

  it("times each line from its first, to the microsecond", () => {
    expect(sinceStart("2026-12-22T22:41:00.000250Z", "2026-12-22T22:41:00Z")).toBe(0.25);
    expect(sinceStart("2026-12-22T22:41:01.5Z", "2026-12-22T22:41:00.5Z")).toBe(1_000);
  });
});

describe("the trace page's back link", () => {
  it("returns to the Live Logs view or the incident it was opened from", () => {
    expect(backTo({ back: "/logs?service=shop-orders&level=error" })).toEqual({
      to: "/logs?service=shop-orders&level=error",
      label: "Live Logs",
    });
    expect(backTo({ back: "/logs" })).toEqual({ to: "/logs", label: "Live Logs" });
    expect(backTo({ back: "/incidents/a1b2" })).toEqual({
      to: "/incidents/a1b2",
      label: "Incident",
    });
  });

  it("goes to Live Logs from anywhere else", () => {
    const live = { to: "/logs", label: "Live Logs" };

    for (const state of [null, undefined, {}, { back: 4 }, { back: "/" }, { back: "/logsy" }]) {
      expect(backTo(state)).toEqual(live);
    }
    for (const back of ["/incidents", "/incidents/", "/incidents/a/b", "//elsewhere/logs"]) {
      expect(backTo({ back })).toEqual(live);
    }
  });
});
