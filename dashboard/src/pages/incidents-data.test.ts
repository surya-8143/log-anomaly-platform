import { describe, expect, it } from "vitest";
import {
  ANY,
  detectedAfter,
  filterOf,
  lanesOrder,
  listFrom,
  notified,
  ordinal,
  paramsOf,
  queryOf,
  samplesOf,
  servicesOf,
  startedBy,
  timelineOf,
  unusualFor,
  type Detail,
  type FaultMatch,
} from "./incidents-data";

const SAMPLE = "4bf92f3577b34da6a3ce929d0e0e4736";
const OTHER = "00f067aa0ba902b7a3ce929d0e0e4736";
const T0 = Date.parse("2026-12-22T10:00:00Z");

/** An ISO time `minutes` after 10:00 UTC. */
function at(minutes: number): string {
  return new Date(T0 + minutes * 60_000).toISOString();
}

function fault(id: number, fields: Partial<FaultMatch> = {}): FaultMatch {
  return {
    id,
    scenario: "db_outage",
    target: "orders-db",
    params: {},
    duration_s: 60,
    requested_at: at(0),
    started_at: at(0.5),
    planned_end: at(1.5),
    ended_at: at(1.5),
    status: "ended",
    error: null,
    campaign_id: null,
    started_by: null,
    until: at(3.5),
    signals: 2,
    first_joined_at: at(2.25),
    ...fields,
  };
}

function line(event_id: string, time: string, trace_id: string | null) {
  return {
    event_id,
    time,
    service: "shop-orders",
    severity: "error",
    template_id: 1,
    message: event_id,
    attributes: {},
    trace_id,
    span_id: null,
  };
}

function detail(fields: Partial<Detail> = {}): Detail {
  return {
    incident_id: "i1",
    status: "resolved",
    severity: "major",
    started_at: at(1),
    last_end_at: at(4.5),
    detected_at: at(2.1),
    opened_at: at(2.2),
    resolved_at: at(9),
    services: ["shop-orders", "shop-storefront"],
    silent_services: ["shop-storefront"],
    error_services: ["shop-orders"],
    windows: 2,
    traces: 1,
    unseen: [],
    sample_traces: [OTHER, SAMPLE],
    timeline: [
      { kind: "opened", severity: "minor", at: at(2.2), notification: "sent" },
      { kind: "escalated", severity: "major", at: at(3), notification: null },
      { kind: "resolved", severity: "major", at: at(9), notification: "expired" },
    ],
    anomalies: [
      {
        anomaly_id: "a1",
        kind: "window",
        start_at: at(1),
        end_at: at(2),
        services: ["shop-orders"],
        trace_id: null,
        score: 12.5,
        threshold: 2,
        lines: 40,
        errors: 9,
        detected_at: at(2.1),
        joined_at: at(2.2),
      },
      {
        anomaly_id: "a2",
        kind: "trace",
        start_at: at(1.5),
        end_at: at(1.51),
        services: ["shop-storefront", "shop-orders", "shop-payments"],
        trace_id: SAMPLE,
        score: null,
        threshold: null,
        lines: 5,
        errors: 4,
        detected_at: at(2.5),
        joined_at: at(2.6),
      },
    ],
    templates: [],
    sample_logs: [line("s1", at(1.5), SAMPLE), line("s2", at(1.505), SAMPLE)],
    error_logs: [],
    faults: [fault(7)],
    ...fields,
  };
}

describe("the incidents' filter", () => {
  it("is read from the address, leaving out words it does not know", () => {
    const params = new URLSearchParams("status=open&severity=critical&service=shop-orders");

    expect(filterOf(params)).toEqual({
      status: "open",
      severity: "critical",
      service: "shop-orders",
    });
    expect(filterOf(new URLSearchParams("status=closed&severity=huge&service="))).toEqual(ANY);
  });

  it("writes only what it sets, to the address and to the API", () => {
    const filter = { status: "resolved", severity: null, service: "shop-payments" } as const;

    expect(paramsOf(filter).toString()).toBe("status=resolved&service=shop-payments");
    expect(paramsOf(ANY).toString()).toBe("");
    expect(filterOf(paramsOf(filter))).toEqual(filter);
    expect(queryOf(filter, null)).toEqual({
      limit: 50,
      status: "resolved",
      service: "shop-payments",
    });
    expect(queryOf(ANY, "next-page")).toEqual({ limit: 50, cursor: "next-page" });
  });

  it("is kept by the incident's back link, which goes nowhere but the list", () => {
    expect(listFrom({ back: "/incidents?status=open" })).toBe("/incidents?status=open");
    expect(listFrom({ back: "/incidents" })).toBe("/incidents");
    for (const state of [null, {}, { back: "/logs" }, { back: "/incidents/i1" }, { back: 3 }]) {
      expect(listFrom(state)).toBe("/incidents");
    }
  });
});

describe("an incident", () => {
  it("was unusual from its start to its last anomaly's end", () => {
    expect(unusualFor(detail())).toBe(3.5 * 60_000);
  });

  it("names its ground truth's starter, and how long the fault took to be found", () => {
    expect(startedBy(fault(1, { started_by: "admin", campaign_id: 3 }))).toBe("the admin");
    expect(startedBy(fault(1, { started_by: "viewer" }))).toBe("the demo");
    expect(startedBy(fault(1, { campaign_id: 3 }))).toBe("campaign 3");
    expect(startedBy(fault(1))).toBe("chaos-controller's own API");

    expect(detectedAfter(fault(1))).toBe(1.75 * 60_000);
    expect(detectedAfter(fault(1, { first_joined_at: at(0.25) }))).toBe(-15_000);
    expect(detectedAfter(fault(1, { started_at: null }))).toBeNull();
  });

  it("says whether Discord was told", () => {
    expect([null, "sent", "expired", "rejected"].map(notified)).toEqual([
      "Discord not told yet",
      "Discord was told",
      "Discord was not told: over an hour late",
      "Discord refused the message",
    ]);
  });

  it("lists its services in the order they alerted, with what each did", () => {
    expect(servicesOf(detail())).toEqual([
      { service: "shop-orders", errors: true, silent: false },
      { service: "shop-storefront", errors: false, silent: true },
    ]);
    expect([1, 2, 3, 4, 11, 12, 13, 21, 102, 111].map(ordinal)).toEqual([
      "1st",
      "2nd",
      "3rd",
      "4th",
      "11th",
      "12th",
      "13th",
      "21st",
      "102nd",
      "111th",
    ]);
  });

  it("groups its sample lines by request, leaving out a request with none", () => {
    expect(samplesOf(detail())).toEqual([
      { traceId: SAMPLE, lines: [line("s1", at(1.5), SAMPLE), line("s2", at(1.505), SAMPLE)] },
    ]);
  });
});

describe("an incident's timeline", () => {
  it("has a lane for the fault, one for each service, then one for the incident", () => {
    const lanes = timelineOf(detail(), T0 + 20 * 60_000);

    expect(lanesOrder(detail())).toEqual(["shop-orders", "shop-storefront", "shop-payments"]);
    expect(lanes.map((lane) => [lane.id, lane.name])).toEqual([
      ["faults", "Chaos fault"],
      ["service-shop-orders", "orders"],
      ["service-shop-storefront", "storefront"],
      ["service-shop-payments", "payments"],
      ["incident", "Incident"],
    ]);
    expect(timelineOf(detail({ faults: [] }), 0)[0]?.id).toBe("service-shop-orders");
  });

  it("draws a fault in place as a bar, and the 2 minutes after it as a margin", () => {
    const [bar, margin] = timelineOf(detail(), 0)[0]?.items ?? [];

    expect([bar?.shape, bar?.start, bar?.end]).toEqual(["bar", T0 + 30_000, T0 + 90_000]);
    expect([margin?.shape, margin?.start, margin?.end]).toEqual([
      "margin",
      T0 + 90_000,
      T0 + 210_000,
    ]);
  });

  it("draws a fault still in place up to now, with no margin yet", () => {
    const now = T0 + 5 * 60_000;
    const running = fault(8, { ended_at: null, until: null, status: "running" });
    const items = timelineOf(detail({ faults: [running] }), now)[0]?.items ?? [];

    expect(items.map((i) => [i.shape, i.start, i.end])).toEqual([["bar", T0 + 30_000, now]]);
    expect(items[0]?.lines).toContain("Still in place");
  });

  it("draws a service's unusual minutes as bars and its requests as dots, in its colour", () => {
    const lanes = timelineOf(detail(), 0);
    const orders = lanes[1]?.items ?? [];
    const storefront = lanes[2]?.items ?? [];

    expect(orders.map((i) => [i.shape, i.start, i.end, i.color])).toEqual([
      ["bar", T0 + 60_000, T0 + 120_000, "var(--series-2)"],
      ["dot", T0 + 90_000, T0 + 90_000, "var(--series-2)"],
    ]);
    expect(storefront.map((i) => [i.shape, i.color])).toEqual([["dot", "var(--series-1)"]]);
    expect(orders[0]?.lines).toContain("Score 12.5, threshold 2");
  });

  it("draws the incident open until it was resolved, or until now, and each event", () => {
    const resolved = timelineOf(detail(), 0).at(-1)?.items ?? [];
    const now = T0 + 6 * 60_000;
    const open = timelineOf(detail({ status: "open", resolved_at: null }), now).at(-1)?.items;

    expect(resolved.map((i) => [i.shape, i.start, i.end])).toEqual([
      ["line", T0 + 132_000, T0 + 540_000],
      ["diamond", T0 + 132_000, T0 + 132_000],
      ["diamond", T0 + 180_000, T0 + 180_000],
      ["diamond", T0 + 540_000, T0 + 540_000],
    ]);
    expect(resolved.slice(1).map((i) => i.title)).toEqual([
      "Opened: minor",
      "Escalated: major",
      "Resolved: major",
    ]);
    expect([open?.[0]?.end, open?.[0]?.title]).toEqual([now, "Open, still"]);
  });
});
