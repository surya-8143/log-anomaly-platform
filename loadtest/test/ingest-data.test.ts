/// <reference types="node" />
// Node's types for reading the recorded minute: the scripts themselves run in k6.
import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import {
  chunksOf,
  linesIn,
  microsOfDay,
  ratePerSecond,
  recordsOf,
  SCOPE,
  sendsPerMinute,
  slope,
  stepsOf,
  total,
  tracesOf,
  wrap,
  type RecordedLine,
} from "../src/ingest-data.ts";

const line = (
  time: string,
  service: string,
  traceId: string | null,
  message = "request completed",
  attributes: Record<string, unknown> = { status_code: 200, route: "/cart" },
): RecordedLine => [
  `2026-12-21T19:26:${time}+00:00`,
  service,
  "info",
  message,
  attributes,
  traceId,
];

const A = "a".repeat(16) + "0123456789abcdef";
const B = "b".repeat(16) + "fedcba9876543210";

// The recorded busy minute the test sends (ADR 0044), as the k6 container reads it.
const RECORDED = new URL(
  "../../services/detector/tests/fixtures/recorded/campaign-4/normal-busy.json",
  import.meta.url,
);

describe("the recorded minute in traces and chunks", () => {
  it("groups lines by trace, in the order each trace began, each in time order", () => {
    const traces = tracesOf([
      line("00.300000", "shop-orders", B),
      line("00.100000", "shop-storefront", A),
      line("00.200000", "shop-storefront", B),
      line("00.400000", "shop-payments", A),
      line("00.500000", "shop-storefront", null),
    ]);

    expect(traces.map((trace) => trace.map((l) => l[0].slice(17, 26)))).toEqual([
      ["00.100000", "00.400000"],
      ["00.200000", "00.300000"],
      ["00.500000"],
    ]);
  });

  it("packs whole traces into chunks of at least the size, the last one smaller", () => {
    const traces = [3, 2, 4, 1].map((n, t) =>
      Array.from({ length: n }, (_, i) => line(`0${i}.000000`, "shop-orders", `${t}`.repeat(32))),
    );

    const chunks = chunksOf(traces, 5);

    expect(chunks.map((chunk) => chunk.map((trace) => trace.length))).toEqual([
      [3, 2],
      [4, 1],
    ]);
    expect(chunks.map(linesIn)).toEqual([5, 5]);
    expect(chunksOf(traces, 100).map(linesIn)).toEqual([10]);
  });

  it("keeps every line of the recorded minute, in whole traces", () => {
    const recorded = JSON.parse(readFileSync(RECORDED, "utf-8")) as { lines: RecordedLine[] };

    const chunks = chunksOf(tracesOf(recorded.lines), 200);

    expect(chunks.map(linesIn).reduce((a, b) => a + b, 0)).toBe(recorded.lines.length);
    const ids = chunks.flatMap((chunk) => chunk.map((trace) => trace[0]?.[5]));
    expect(new Set(ids).size).toBe(ids.length); // no trace split between chunks
  });
});

describe("a time of day", () => {
  it("is read to the microsecond, with or without a fraction", () => {
    expect(microsOfDay("2026-12-21T19:26:00.028000+00:00")).toBe(
      (19 * 3600 + 26 * 60) * 1_000_000 + 28_000,
    );
    expect(microsOfDay("2026-12-21T00:00:01.5+00:00")).toBe(1_500_000);
    expect(microsOfDay("2026-12-21T00:00:01Z")).toBe(1_000_000);
    expect(() => microsOfDay("yesterday")).toThrow();
  });
});

describe("the messages a chunk becomes", () => {
  const chunk = [
    [line("00.100000", "shop-storefront", A), line("00.350000", "shop-orders", A)],
    [line("10.000000", "shop-storefront", B, "cart viewed", { items: 2, gift: false })],
  ];

  it("is one message per service, keyed by it, in the Collector's OTLP JSON", () => {
    const records = recordsOf(chunk, 1_800_000_000_000_000, 7);

    expect(records.map((r) => r.key)).toEqual(["shop-storefront", "shop-orders"]);
    const storefront = records[0]?.value.resourceLogs[0];
    expect(storefront?.resource.attributes).toEqual([
      { key: "service.name", value: { stringValue: "shop-storefront" } },
    ]);
    expect(storefront?.scopeLogs[0]?.scope.name).toBe(SCOPE);
    const second = storefront?.scopeLogs[0]?.logRecords[1];
    expect(second).toMatchObject({
      severityNumber: 9,
      severityText: "info",
      body: { stringValue: "cart viewed" },
    });
    expect(second?.attributes).toEqual([
      { key: "items", value: { doubleValue: 2 } },
      { key: "gift", value: { boolValue: false } },
      { key: "log.iostream", value: { stringValue: "stdout" } },
    ]);
  });

  it("starts every trace at the given time, its lines as far apart as recorded", () => {
    const records = recordsOf(chunk, 1_800_000_000_000_000, 7);
    const times = records.flatMap((r) =>
      r.value.resourceLogs.flatMap((logs) =>
        logs.scopeLogs.flatMap((scope) => scope.logRecords.map((rec) => rec.timeUnixNano)),
      ),
    );

    // storefront A, storefront B (its own trace: the same start), orders A 250 ms later
    expect(times).toEqual(["1800000000000000000", "1800000000000000000", "1800000000250000000"]);
  });

  it("gives the traces new IDs for each send, the same within it", () => {
    const idsOf = (send: number): (string | undefined)[] =>
      recordsOf(chunk, 0, send).flatMap(
        (r) => r.value.resourceLogs[0]?.scopeLogs[0]?.logRecords.map((rec) => rec.traceId) ?? [],
      );

    const first = idsOf(1);
    const again = idsOf(2);

    expect(first).toEqual([
      "00000000000000010123456789abcdef",
      "0000000000000001fedcba9876543210",
      "00000000000000010123456789abcdef",
    ]);
    expect(first.every((id) => /^[0-9a-f]{32}$/.test(id ?? ""))).toBe(true);
    expect(again[0]).toBe("00000000000000020123456789abcdef");
    expect(new Set([...first, ...again]).size).toBe(4); // 2 traces, 2 sends
  });

  it("leaves out the trace ID of a line that has none", () => {
    const records = recordsOf([[line("00.000000", "shop-payments", null)]], 0, 1);

    expect(records[0]?.value.resourceLogs[0]?.scopeLogs[0]?.logRecords[0]).not.toHaveProperty(
      "traceId",
    );
  });

  it("wraps other values as their JSON text", () => {
    expect(wrap("x")).toEqual({ stringValue: "x" });
    expect(wrap(502)).toEqual({ doubleValue: 502 });
    expect(wrap(true)).toEqual({ boolValue: true });
    expect(wrap({ type: "Error" })).toEqual({ stringValue: '{"type":"Error"}' });
    expect(wrap(null)).toEqual({ stringValue: "null" });
  });
});

describe("the steps", () => {
  it("follow one another, each held as long", () => {
    expect(stepsOf([100, 200, 400], 60)).toEqual([
      { rate: 100, startS: 0, durationS: 60 },
      { rate: 200, startS: 60, durationS: 60 },
      { rate: 400, startS: 120, durationS: 60 },
    ]);
  });

  it("send as many requests a minute as the rate needs, at least one", () => {
    expect(sendsPerMinute(1000, 200)).toBe(300);
    expect(sendsPerMinute(125, 201)).toBe(37);
    expect(sendsPerMinute(1, 200)).toBe(1);
  });
});

describe("the services' metrics", () => {
  const text = [
    "# HELP ingestor_records_total Log records read from logs.raw, per service",
    "# TYPE ingestor_records_total counter",
    'ingestor_records_total{service="shop-orders"} 120.0',
    'ingestor_records_total{service="shop-storefront"} 1080.0',
    'ingestor_records_created{service="shop-orders"} 1.79e+09',
    'ingestor_consumer_lag_messages{partition="0"} 3.0',
    'ingestor_consumer_lag_messages{partition="2"} 4.0',
    "detector_lines_total 5e+03",
  ].join("\n");

  it("add up over the label sets, by the whole name", () => {
    expect(total(text, "ingestor_records_total")).toBe(1200);
    expect(total(text, "ingestor_consumer_lag_messages")).toBe(7);
    expect(total(text, "detector_lines_total")).toBe(5000);
  });

  it("are null when the service does not report them", () => {
    expect(total(text, "ingestor_records")).toBeNull();
    expect(total("", "detector_lines_total")).toBeNull();
  });
});

describe("rates and slopes", () => {
  it("measure a lag that grows, stays or falls", () => {
    const growing = [0, 5, 10, 15].map((t) => ({ atS: t, value: 100 + 40 * t }));
    const flat = [0, 5, 10, 15].map((t, i) => ({ atS: t, value: [10, 12, 9, 11][i] ?? 0 }));

    expect(slope(growing)).toBeCloseTo(40);
    expect(Math.abs(slope(flat))).toBeLessThan(0.5);
    expect(slope(growing.map((s) => ({ ...s, value: -s.value })))).toBeCloseTo(-40);
    expect(slope([{ atS: 0, value: 3 }])).toBe(0);
    expect(
      slope([
        { atS: 1, value: 3 },
        { atS: 1, value: 9 },
      ]),
    ).toBe(0);
  });

  it("count a counter's growth a second", () => {
    expect(ratePerSecond({ atS: 10, value: 100 }, { atS: 20, value: 2100 })).toBe(200);
    expect(ratePerSecond({ atS: 10, value: 100 }, { atS: 10, value: 200 })).toBe(0);
  });
});
