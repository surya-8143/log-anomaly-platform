import { describe, expect, it } from "vitest";
import {
  alertLine,
  askedByWords,
  atWork,
  baselineOf,
  comparison,
  differenceWritten,
  driftSeries,
  driftTotals,
  eventWords,
  metricName,
  metricsOf,
  offsetMinutes,
  otherTags,
  retrainingState,
  runningState,
  runsEvery,
  thresholdsOf,
  titleOf,
  tookWords,
  versionOf,
  type Drift,
  type Model,
  type ModelEvent,
  type Retraining,
  type RetrainingPage,
  type SpreadBin,
  type Version,
} from "./models-data";

const T0 = Date.parse("2026-12-22T10:00:00Z");
const HOUR = 3_600_000;

function version(n: number, fields: Partial<Version> = {}): Version {
  return {
    version: n,
    created_at: "2026-12-17T10:00:00Z",
    status: "READY",
    description: null,
    run_id: null,
    aliases: [],
    metrics: {},
    tags: {},
    ...fields,
  };
}

function model(fields: Partial<Model> = {}): Model {
  return {
    name: "shop_windows",
    description: null,
    updated_at: "2026-12-17T10:00:00Z",
    aliases: {},
    champion: null,
    versions: [],
    running: null,
    ...fields,
  };
}

describe("versions", () => {
  it("list logad's metrics in their order, then any other by name", () => {
    const m = model({
      versions: [
        version(2, { metrics: { test_f1: "0.9", zeta: "1", dev_faults_caught: "9/9" } }),
        version(1, { metrics: { val_f1: "0.8", alpha: "2" } }),
      ],
    });
    expect(metricsOf(m)).toEqual(["val_f1", "test_f1", "dev_faults_caught", "alpha", "zeta"]);
    expect(metricName("val_average_precision")).toBe("Average precision, validation");
    expect(metricName("dev_false_alarms_per_hour")).toBe("dev false alarms per hour");
  });

  it("are named by their title, else their number", () => {
    expect(titleOf(version(3, { tags: { title: "LogBERT-lite" } }))).toBe("LogBERT-lite");
    expect(titleOf(version(3))).toBe("Version 3");
  });

  it("have one threshold, or one for each service in colour order", () => {
    expect(thresholdsOf(version(1, { tags: { threshold: "0.5" } }))).toEqual([
      { service: null, value: "0.5" },
    ]);
    const each = version(2, {
      tags: {
        "threshold.shop-payments": "2.0297",
        "threshold.shop-orders": "2.00047",
        "threshold.shop-storefront": "4.37982",
        threshold_from: "the held-out minutes", // not a threshold
      },
    });
    expect(thresholdsOf(each).map((t) => t.service)).toEqual([
      "shop-storefront",
      "shop-orders",
      "shop-payments",
    ]);
  });

  it("know the span of their training data, if the tag says it", () => {
    const tags = { baseline: "2026-12-16T14:35:00+00:00 to 2026-12-17T14:25:00+00:00" };
    expect(baselineOf(version(1, { tags }))).toEqual({
      since: Date.parse("2026-12-16T14:35:00Z"),
      until: Date.parse("2026-12-17T14:25:00Z"),
    });
    const three = "2026-12-16T00:00:00Z to 2026-12-17T00:00:00Z to 2026-12-18T00:00:00Z";
    for (const baseline of ["", "2026-12-16", "soon to later", three]) {
      expect(baselineOf(version(1, { tags: { baseline } }))).toBeNull();
    }
    expect(baselineOf(version(1))).toBeNull();
  });

  it("show the tags the table does not, by name", () => {
    const v = version(1, {
      tags: {
        title: "PCA",
        threshold: "2",
        "threshold.shop-orders": "2",
        sha256: "ab",
        dataset: "x",
      },
    });
    expect(otherTags(v)).toEqual([
      ["dataset", "x"],
      ["sha256", "ab"],
    ]);
  });

  it("are found by alias", () => {
    const m = model({ aliases: { champion: 2 }, versions: [version(2), version(1)] });
    expect(versionOf(m, "champion")?.version).toBe(2);
    expect(versionOf(m, "challenger")).toBeUndefined();
  });
});

describe("what the detector runs", () => {
  const since = "2026-12-21T06:45:00Z";

  it("says when it is the champion, and when it is not", () => {
    expect(runningState(model())).toEqual({
      level: null,
      label: "No record of the detector running it",
    });
    expect(
      runningState(model({ champion: 2, running: { version: 2, since, took: "loaded" } })),
    ).toEqual({ level: "good", label: "The detector runs the champion, v2" });
    expect(
      runningState(model({ champion: 2, running: { version: 1, since, took: "cached" } })),
    ).toEqual({ level: "warning", label: "The detector runs v1, not the champion v2" });
    expect(runningState(model({ running: { version: 1, since, took: "loaded" } }))).toEqual({
      level: "warning",
      label: "The detector runs v1; no champion",
    });
    expect(
      runningState(model({ champion: 2, running: { version: null, since, took: "loaded" } })),
    ).toEqual({
      level: "warning",
      label: "The detector runs a copy from a folder, not the registry",
    });
  });

  it("says how it came to run it", () => {
    expect([tookWords("loaded"), tookWords("cached"), tookWords("swapped")]).toEqual([
      "loaded at start",
      "from its cache at start",
      "swapped in",
    ]);
  });
});

describe("the champion and the challenger", () => {
  const hdfs = model({
    name: "hdfs_v1_detector",
    aliases: { champion: 3, challenger: 1 },
    champion: 3,
    versions: [
      version(3, { metrics: { val_f1: "0.9827", test_f1: "0.9165" } }),
      version(1, { metrics: { val_f1: "0.8905", test_f1: "0.9794", dev_faults_caught: "9/9" } }),
    ],
  });

  it("are compared metric by metric: the challenger's less the champion's", () => {
    const compared = comparison(hdfs);
    expect([compared?.champion.version, compared?.challenger.version]).toEqual([3, 1]);
    expect(compared?.rows).toEqual([
      {
        key: "val_f1",
        name: "F1, validation",
        champion: "0.9827",
        challenger: "0.8905",
        difference: expect.closeTo(-0.0922, 10),
      },
      {
        key: "test_f1",
        name: "F1, test",
        champion: "0.9165",
        challenger: "0.9794",
        difference: expect.closeTo(0.0629, 10),
      },
      // Not two numbers: no difference.
      {
        key: "dev_faults_caught",
        name: "Chaos faults caught, dev set",
        champion: null,
        challenger: "9/9",
        difference: null,
      },
    ]);
  });

  it("are not compared without a challenger, or when both are one version", () => {
    expect(comparison(model({ aliases: { champion: 2 }, versions: [version(2)] }))).toBeNull();
    expect(
      comparison(model({ aliases: { champion: 2, challenger: 2 }, versions: [version(2)] })),
    ).toBeNull();
    expect(
      comparison(model({ aliases: { champion: 2, challenger: 9 }, versions: [version(2)] })),
    ).toBeNull();
  });

  it("write a difference with its sign", () => {
    expect([0.0629, -0.0662, 0, 0.123456].map(differenceWritten)).toEqual([
      "+0.0629",
      "−0.0662",
      "0",
      "+0.1235",
    ]);
  });
});

describe("the models' events", () => {
  function event(kind: ModelEvent["kind"], fields: Partial<ModelEvent> = {}): ModelEvent {
    return {
      event_id: 1,
      at: "2026-12-21T06:45:00Z",
      model: "shop_windows",
      kind,
      version: 2,
      sha256: null,
      previous: null,
      detail: null,
      ...fields,
    };
  }

  it("are put in words", () => {
    expect(eventWords(event("loaded"))).toBe("Loaded v2 at start");
    expect(eventWords(event("loaded", { version: null }))).toBe(
      "Loaded a copy from a folder at start",
    );
    expect(eventWords(event("cached"))).toBe("Took v2 from its cache at start");
    expect(eventWords(event("swapped", { previous: 1 }))).toBe("Swapped v1 for v2");
    expect(eventWords(event("refused", { version: 3 }))).toBe("Refused v3");
    expect(eventWords(event("passed"))).toBe("New: v2 beat the champion in its exam");
    expect(eventWords(event("rejected"))).toBe("New: v2 did not pass its exam");
    expect(eventWords(event("shadow"))).toBe("Put v2 on trial, alerting nobody");
    expect(eventWords(event("promoted", { previous: 1 }))).toBe("Made v2 the champion");
    expect(eventWords(event("dropped"))).toBe("Dropped v2");
  });
});

describe("retrainings", () => {
  function run(fields: Partial<Retraining> = {}): Retraining {
    return {
      run_id: 1,
      asked_by: "schedule",
      started_at: "2026-12-20T21:30:00Z",
      ended_at: "2026-12-20T21:31:00Z",
      status: "trained",
      detail: null,
      results: [],
      ...fields,
    };
  }
  const page = (fields: Partial<RetrainingPage> = {}): RetrainingPage => ({
    items: [run()],
    next: null,
    waiting: null,
    ...fields,
  });

  it("say who asked", () => {
    expect(askedByWords("schedule")).toBe("The weekly timetable");
    expect(askedByWords("admin")).toBe("The admin, here");
    expect(askedByWords("hand")).toBe("By hand");
  });

  it("are read often only while one is asked for or at work", () => {
    const running = run({ status: "running", ended_at: null });
    const waiting = { request_id: 1, at: "2026-12-22T10:00:00Z" };
    expect(runsEvery(undefined)).toBe(30_000);
    expect(runsEvery(page())).toBe(30_000);
    expect(runsEvery(page({ waiting }))).toBe(5_000);
    expect(runsEvery(page({ items: [running] }))).toBe(5_000);
    expect(atWork(page())).toBeUndefined();
    expect(atWork(page({ items: [running, run()] }))).toBe(running);
  });

  it("say how each new version did, against the one it had to beat", () => {
    const results = [
      { model: "shop_windows", version: 6, champion_version: 5, passed: true, why: "caught more" },
      { model: "shop_traces", version: 3, champion_version: 2, passed: false, why: "missed one" },
    ];
    expect(retrainingState(run({ results }))).toEqual([
      { level: "good", label: "shop_windows: v6 beat v5 and went on trial", why: "caught more" },
      { level: null, label: "shop_traces: v3 did not beat v2", why: "missed one" },
    ]);
    const nameless = { ...results[1]!, version: null, champion_version: null };
    expect(retrainingState(run({ results: [nameless] }))[0]?.label).toBe(
      "shop_traces: a new version did not beat the champion",
    );
  });

  it("say why nothing was trained: too little data is no failure", () => {
    expect(retrainingState(run({ status: "running" }))).toEqual([
      { level: null, label: "At work", why: null },
    ]);
    expect(retrainingState(run({ status: "nothing", detail: "2.0 hours" }))).toEqual([
      { level: null, label: "Trained nothing: too little to learn from", why: "2.0 hours" },
    ]);
    expect(retrainingState(run({ status: "failed", detail: "it was cut off" }))).toEqual([
      { level: "serious", label: "Failed", why: "it was cut off" },
    ]);
  });
});

describe("drift", () => {
  function bin(hours: number, service: string, fields: Partial<SpreadBin> = {}): SpreadBin {
    return {
      start_at: new Date(T0 + hours * HOUR).toISOString(),
      service,
      minutes: 60,
      left_out: 0,
      median: 0.2,
      p95: 0.8,
      highest: 1.5,
      alerts: 1,
      versions: [2],
      ...fields,
    };
  }
  const drift: Drift = {
    since: new Date(T0).toISOString(),
    until: new Date(T0 + 4 * HOUR).toISOString(),
    step_s: 3600,
    items: [
      bin(0, "shop-orders", { median: 0.1 }),
      bin(0, "shop-storefront", { median: 0.5, alerts: 4, highest: 9 }),
      bin(1, "shop-orders", { minutes: 0, left_out: 60, median: null, highest: null, alerts: 0 }),
      bin(3, "shop-orders", { median: 0.3, left_out: 2 }), // hour 2 has none
    ],
  };

  it("draws a line a service, in colour order, broken where a bin is missing", () => {
    const series = driftSeries(drift, (b) => b.median);
    expect(series.map((s) => [s.id, s.name, s.color])).toEqual([
      ["shop-storefront", "storefront", "var(--series-1)"],
      ["shop-orders", "orders", "var(--series-2)"],
    ]);
    expect(series[1]?.points).toEqual([
      { t: T0, v: 0.1 },
      { t: T0 + HOUR, v: null }, // every minute in a fault's span
      { t: T0 + 2 * HOUR, v: null }, // the gap
      { t: T0 + 3 * HOUR, v: 0.3 },
    ]);
  });

  it("draws the alert line at 1 in every bin", () => {
    expect(alertLine(drift)).toEqual({
      name: "Alert line",
      points: [0, 1, 3].map((h) => ({ t: T0 + h * HOUR, v: 1 })),
    });
  });

  it("adds up each service's minutes and alerts over the span", () => {
    expect(driftTotals(drift)).toEqual([
      { service: "shop-storefront", minutes: 60, leftOut: 0, alerts: 4, highest: 9 },
      { service: "shop-orders", minutes: 120, leftOut: 62, alerts: 2, highest: 1.5 },
    ]);
    const quiet = { ...drift, items: [bin(0, "shop-orders", { highest: null })] };
    expect(driftTotals(quiet)[0]?.highest).toBeNull();
  });

  it("asks for bins on the reader's clock", () => {
    // The tests run in Asia/Kolkata (vite.config.ts): 5 h 30 min ahead of UTC.
    expect(offsetMinutes(new Date(T0))).toBe(330);
  });
});
