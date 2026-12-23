import type { Anomaly as LiveAnomaly } from "contracts";
import { describe, expect, it } from "vitest";
import type { components } from "@/api/schema";
import { clock, duration, moment } from "@/charts/format";
import {
  MAX_LIVE,
  WATCH_EVERY_MS,
  clockOffset,
  elapsed,
  faultParam,
  inPlace,
  keepLive,
  labLanes,
  foldedOf,
  lasted,
  later,
  liveSignOf,
  pollEvery,
  signOf,
  signsIn,
  startBlocked,
  stopwatchOf,
  stretchOf,
  stretchWords,
  titleOf,
  verdictWords,
  type Fault,
  type FaultDetail,
  type Scenarios,
  type Sign,
  type TookIt,
} from "./chaos-lab-data";

const T0 = Date.parse("2026-12-22T10:00:00Z");

/** An ISO time `minutes` after 10:00 UTC. */
function at(minutes: number): string {
  return new Date(T0 + minutes * 60_000).toISOString();
}

function ms(minutes: number): number {
  return T0 + minutes * 60_000;
}

function fault(id: number, fields: Partial<Fault> = {}): Fault {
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
    started_by: "viewer",
    ...fields,
  };
}

function took(incident_id: string, fields: Partial<TookIt> = {}): TookIt {
  return {
    incident_id,
    status: "open",
    severity: "major",
    signals: 2,
    first_detected_at: at(3),
    first_joined_at: at(3.5),
    ...fields,
  };
}

function detail(fields: Partial<FaultDetail> = {}): FaultDetail {
  return {
    ...fault(7),
    until: at(3.5),
    incidents: [],
    first_detected_at: null,
    first_joined_at: null,
    time_to_detect_s: null,
    judged_until: at(2),
    judged_minutes: 9,
    verdict: "watching",
    checked_at: at(2.5),
    ...fields,
  };
}

function sign(id: string, start: number, fields: Partial<Sign> = {}): Sign {
  return {
    id,
    kind: "window",
    start: ms(start),
    end: ms(start + 1),
    detectedAt: ms(start + 1.5),
    services: ["shop-orders"],
    traceId: null,
    score: 0.9,
    threshold: 0.5,
    lines: 12,
    errors: 3,
    ...fields,
  };
}

const SCENARIOS: Scenarios = { items: [], next_start_at: null, demo_every_s: 600 };

describe("the scenarios", () => {
  it("names chaos-controller's six, and any other by its code name", () => {
    expect(titleOf("db_outage")).toBe("Database outage");
    expect(titleOf("slow_payments")).toBe("Slow payments");
    expect(titleOf("cpu_hog")).toBe("Cpu hog");
  });

  it("finds the newest fault still starting or in place", () => {
    const newestFirst = [
      fault(4, { status: "ended" }),
      fault(3, { status: "running" }),
      fault(2, { status: "starting" }),
    ];
    expect(inPlace(newestFirst)?.id).toBe(3);
    expect(inPlace([fault(5, { status: "starting" }), ...newestFirst])?.id).toBe(5);
    expect(inPlace([fault(1, { status: "stopped" }), fault(0, { status: "failed" })])).toBeNull();
  });

  it("blocks a start while a fault is in place", () => {
    const running = [fault(3, { status: "running", scenario: "slow_payments" })];
    expect(startBlocked(SCENARIOS, running, ms(0))).toBe(
      "Fault 3 (Slow payments) is in place: chaos-controller runs one fault at a time.",
    );
    expect(startBlocked(undefined, running, ms(0))).not.toBeNull();
  });

  it("blocks the demo until its next start, in whole seconds", () => {
    const waiting = { ...SCENARIOS, next_start_at: at(5) };
    expect(startBlocked(waiting, [], ms(5) - 90_500)).toBe(
      "The demo starts one fault every 10 min: the next one in 1 min 31 s.",
    );
    expect(startBlocked(waiting, [], ms(5))).toBeNull();
    expect(startBlocked(waiting, [], ms(6))).toBeNull();
    expect(startBlocked(SCENARIOS, [fault(1)], ms(0))).toBeNull();
    expect(startBlocked(undefined, [], ms(0))).toBeNull();
  });
});

describe("the watched fault", () => {
  it("is in the address as a positive whole number", () => {
    const of = (query: string) => faultParam(new URLSearchParams(query));
    expect(of("fault=12")).toBe(12);
    expect(of("fault=1")).toBe(1);
    expect(of("")).toBeNull();
    for (const bad of ["0", "-1", "1.5", "012", "12a", "", "1e3", "1".repeat(16)]) {
      expect(of(`fault=${bad}`)).toBeNull();
    }
  });

  it("is read again while it starts, is in place, or is still watched", () => {
    expect(pollEvery(undefined)).toBe(false);
    expect(pollEvery(detail({ verdict: "watching" }))).toBe(WATCH_EVERY_MS);
    expect(pollEvery(detail({ verdict: "starting", status: "starting" }))).toBe(WATCH_EVERY_MS);
    expect(pollEvery(detail({ verdict: "detected", status: "running" }))).toBe(WATCH_EVERY_MS);
    expect(pollEvery(detail({ verdict: "detected", status: "ended" }))).toBe(false);
    expect(pollEvery(detail({ verdict: "missed", status: "stopped" }))).toBe(false);
    expect(pollEvery(detail({ verdict: "failed", status: "failed" }))).toBe(false);
    expect(pollEvery(detail({ verdict: "unjudged", status: "ended" }))).toBe(false);
  });

  it("sets the page's clock by the API's", () => {
    expect(clockOffset(at(1), ms(1) - 250)).toBe(250);
    expect(clockOffset(at(1), ms(1) + 40)).toBe(-40);
  });

  it("runs the stopwatch from the injection until an incident takes a sign", () => {
    expect(stopwatchOf(detail())).toEqual({ state: "running", since: ms(0.5) });
    expect(stopwatchOf(detail({ verdict: "detected", time_to_detect_s: 179.75 }))).toEqual({
      state: "stopped",
      ms: 179_750,
    });
    expect(stopwatchOf(detail({ verdict: "missed" }))).toEqual({
      state: "none",
      why: "not detected",
    });
    expect(stopwatchOf(detail({ verdict: "unjudged" }))).toEqual({
      state: "none",
      why: "not judged",
    });
    expect(stopwatchOf(detail({ verdict: "starting", started_at: null }))).toEqual({
      state: "waiting",
    });
    expect(stopwatchOf(detail({ verdict: "failed", started_at: null }))).toEqual({
      state: "none",
      why: "never injected",
    });
  });

  it("reads the running stopwatch by the API's clock, never below zero", () => {
    expect(elapsed(ms(0.5), ms(1.5), 0)).toBe(60_000);
    expect(elapsed(ms(0.5), ms(1.5), 250)).toBe(60_250);
    expect(elapsed(ms(0.5), ms(0.5) - 300, 0)).toBe(0);
  });

  it("takes the later of the detector's two reports", () => {
    expect(later(at(2), at(3))).toBe(at(3));
    expect(later(at(3), at(2))).toBe(at(3));
    expect(later(null, at(2))).toBe(at(2));
    expect(later(at(2), null)).toBe(at(2));
    expect(later(null, null)).toBeNull();
  });

  it("says what its verdict means", () => {
    const judged = `The detector has judged the lines up to ${clock(new Date(ms(2)))}.`;
    expect(verdictWords(detail({ until: null, ended_at: null }), at(2))).toBe(
      `In place. The detector scores each minute once it is over, and the correlator opens an incident from its anomalies. ${judged}`,
    );
    expect(verdictWords(detail(), at(2))).toBe(
      `Healed. Its signs still count until ${clock(new Date(ms(3.5)))}, 2 minutes after. ${judged}`,
    );
    expect(verdictWords(detail(), null)).toContain("The detector has not scored a minute yet.");
    expect(verdictWords(detail({ verdict: "missed" }), at(5))).toBe(
      "No incident took a sign of it, though the detector scored its minutes and has judged a whole minute past its span.",
    );
    const detected = detail({
      verdict: "detected",
      incidents: [took("0123456789abcdef0123456789abcdef"), took("ffff")],
      time_to_detect_s: 180,
    });
    expect(verdictWords(detected, at(2))).toBe(
      "Incident 01234567 took its first sign 3 min after the injection.",
    );
    expect(verdictWords(detail({ verdict: "unjudged" }), at(5))).toBe(
      "The detector scored none of its minutes: it was not running then, so whether the platform would have noticed is not known.",
    );
    expect(verdictWords(detail({ verdict: "starting" }), null)).toBe(
      "chaos-controller is injecting it.",
    );
    expect(verdictWords(detail({ verdict: "failed", error: "toxiproxy refused" }), null)).toBe(
      "chaos-controller could not inject it: toxiproxy refused",
    );
    expect(verdictWords(detail({ verdict: "failed" }), null)).toBe(
      "chaos-controller could not inject it.",
    );
  });

  it("says how long a fault was in place", () => {
    expect(lasted(fault(1))).toBe("1 min");
    expect(lasted(fault(1, { ended_at: null }))).toBe("In place");
    expect(lasted(fault(1, { started_at: null, ended_at: null }))).toBe("Never injected");
  });

  it("folds a fault's row into a line", () => {
    const at = moment(new Date(fault(1).requested_at));
    expect(foldedOf(fault(1))).toBe(`${at}, in place for 1 min; ended, by the demo`);
    expect(
      foldedOf(fault(1, { ended_at: null, status: "running", started_by: null, campaign_id: 4 })),
    ).toBe(`${at}, in place now; running, by campaign 4`);
    expect(
      foldedOf(fault(1, { started_at: null, ended_at: null, status: "failed", started_by: null })),
    ).toBe(`${at}, never injected; failed, by chaos-controller's own API`);
  });
});

describe("its signs", () => {
  const rest: components["schemas"]["Anomaly"] = {
    anomaly_id: "a1",
    kind: "trace",
    detected_at: at(2),
    start_at: at(1),
    end_at: at(1.01),
    services: ["shop-orders", "shop-payments"],
    trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
    score: null,
    threshold: null,
    lines: 9,
    errors: 2,
    keys: ["k1"],
    unseen: [],
    model: "shop_traces",
    model_version: 3,
  };

  it("reads the same from the API's list and from the live feed", () => {
    const live: LiveAnomaly = {
      anomaly_id: "a1",
      kind: "trace",
      detected_at: at(2),
      start: at(1),
      end: at(1.01),
      services: ["shop-orders", "shop-payments"],
      trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
      score: null,
      threshold: null,
      lines: 9,
      errors: 2,
      keys: ["k1"],
      unseen: [],
      model: "shop_traces",
      model_version: 3,
    };
    expect(liveSignOf(live)).toEqual(signOf(rest));
    expect(signOf(rest)).toMatchObject({ start: ms(1), end: ms(1.01), detectedAt: ms(2) });
  });

  it("keeps the newest of the live feed's, each once", () => {
    const kept = keepLive([sign("a", 1), sign("b", 2)], sign("a", 3));
    expect(kept.map((s) => [s.id, s.start])).toEqual([
      ["b", ms(2)],
      ["a", ms(3)],
    ]);
    let many: Sign[] = [];
    for (let i = 0; i < MAX_LIVE + 5; i++) many = keepLive(many, sign(`s${i}`, i));
    expect(many).toHaveLength(MAX_LIVE);
    expect(many[0]?.id).toBe("s5");
  });

  it("runs from a minute before the injection to 3 minutes after a healed fault's span", () => {
    expect(stretchOf(detail())).toEqual({ since: ms(-0.5), until: ms(6.5) });
    expect(stretchOf(detail({ until: null, ended_at: null }))).toEqual({
      since: ms(-0.5),
      until: null,
    });
    expect(stretchOf(detail({ started_at: null }))).toBeNull();
    expect(stretchWords({ since: 0, until: null })).toBe("since a minute before the injection");
    expect(stretchWords({ since: 0, until: 1 })).toBe(
      "from a minute before the injection to 3 minutes after its span",
    );
  });

  it("merges both sources in the stretch, in time order", () => {
    // c comes before a, at the same start: the IDs settle it.
    const read = [sign("b", 2), sign("old", -2), sign("c", 1), sign("late", 9)];
    const live = [sign("a", 1), sign("b", 2, { lines: 99 })];
    const merged = signsIn(read, live, { since: ms(-1), until: ms(8) });
    expect(merged.map((s) => s.id)).toEqual(["a", "c", "b"]);
    expect(merged.find((s) => s.id === "b")?.lines).toBe(99);
    expect(signsIn(read, live, { since: ms(1), until: null })).toHaveLength(4);
    expect(signsIn(read, live, { since: ms(1) + 1, until: null })).toHaveLength(2);
    expect(signsIn(read, live, { since: ms(1), until: ms(2) })).toHaveLength(3);
    expect(signsIn(read, live, { since: ms(1), until: ms(2) - 1 })).toHaveLength(2);
  });
});

describe("the timeline", () => {
  const injected = ms(0.5);

  it("draws nothing before the injection", () => {
    expect(labLanes(detail({ started_at: null }), [sign("a", 1)], at(2), ms(3))).toEqual([]);
  });

  it("has the fault, the detector, each service, then the incidents", () => {
    const signs = [
      sign("a", 1, { services: ["shop-payments"] }),
      sign("b", 2, { services: ["shop-storefront", "shop-orders"] }),
    ];
    const lanes = labLanes(detail({ incidents: [took("i1")] }), signs, at(2), ms(3));
    expect(lanes.map((l) => [l.id, l.name])).toEqual([
      ["fault", "Chaos fault"],
      ["detector", "Detector"],
      ["service-shop-storefront", "storefront"],
      ["service-shop-orders", "orders"],
      ["service-shop-payments", "payments"],
      ["incidents", "Incidents"],
    ]);
    expect(lanes[0]?.items.map((i) => [i.shape, i.start, i.end])).toEqual([
      ["bar", injected, ms(1.5)],
      ["margin", ms(1.5), ms(3.5)],
    ]);
  });

  it("draws how far the detector has judged, from the injection", () => {
    const line = labLanes(detail(), [], at(2), ms(3))[1]?.items[0];
    expect(line).toMatchObject({ shape: "line", start: injected, end: ms(2) });
    expect(line?.title).toBe(`Judged up to ${clock(new Date(ms(2)))}`);
    expect(line?.lines).toContain(`${duration(90_000)} of lines since the injection`);
    expect(labLanes(detail(), [], at(0.5), ms(3))[1]?.items).toEqual([]);
    expect(labLanes(detail(), [], null, ms(3))[1]?.items).toEqual([]);
  });

  it("draws no detector line when it scored none of the span's minutes", () => {
    expect(labLanes(detail({ judged_minutes: 0 }), [], at(9), ms(3))[1]?.items).toEqual([]);
  });

  it("cuts the detector's line at the stretch's end", () => {
    const line = labLanes(detail(), [], at(90), ms(3))[1]?.items[0];
    expect(line).toMatchObject({ start: injected, end: ms(6.5) });
    expect(line?.title).toBe(`Judged past ${clock(new Date(ms(6.5)))}`);
    expect(line?.lines).toEqual([
      `Every service's minutes are scored up to ${moment(new Date(ms(90)))}`,
    ]);
    const open = labLanes(detail({ until: null, ended_at: null }), [], at(90), ms(91));
    expect(open[1]?.items[0]).toMatchObject({
      end: ms(90),
      title: `Judged up to ${clock(new Date(ms(90)))}`,
    });
  });

  it("draws an unusual minute as a bar and a request as a dot", () => {
    const signs = [
      sign("w", 1),
      sign("t", 2, { kind: "trace", end: ms(2) + 1_250, traceId: "4bf92f35aaaa", score: null }),
    ];
    const items = labLanes(detail(), signs, at(2), ms(3))[2]?.items ?? [];
    expect(items.map((i) => [i.shape, i.start, i.end])).toEqual([
      ["bar", ms(1), ms(2)],
      ["dot", ms(2), ms(2)],
    ]);
    expect(items[0]?.lines).toContain("Score 0.9, threshold 0.5");
    expect(items[1]?.lines[0]).toBe("Trace 4bf92f35, 1.25 s long");
    expect(items[1]?.lines).toContain(`Found at ${clock(new Date(ms(3.5)))}`);
  });

  it("marks when each incident took its first sign", () => {
    const lanes = labLanes(
      detail({ incidents: [took("0123456789abcdef", { signals: 3 })] }),
      [],
      at(2),
      ms(3),
    );
    const diamond = lanes.at(-1)?.items[0];
    expect(diamond).toMatchObject({ shape: "diamond", start: ms(3.5), end: ms(3.5) });
    expect(diamond?.title).toBe("Incident 01234567 took its first sign");
    expect(diamond?.lines).toEqual(
      expect.arrayContaining([
        "3 min after the injection",
        "3 of its anomalies are signs of the fault",
        "major, open",
      ]),
    );
  });

  it("draws a fault in place until now", () => {
    const lanes = labLanes(detail({ ended_at: null, until: null }), [], at(2), ms(4));
    expect(lanes[0]?.items.map((i) => [i.shape, i.start, i.end])).toEqual([
      ["bar", injected, ms(4)],
    ]);
  });
});
