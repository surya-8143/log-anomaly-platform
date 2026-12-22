/**
 * Reader side of the message contracts in TypeScript (ADR 0027): ajv, as a TypeScript
 * reader would use it, accepts every valid example and refuses every invalid one; the
 * generated types describe what it accepts.
 *
 * The same examples are checked in Python (libs/py-common/tests/test_contracts.py).
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { Ajv2020 } from "ajv/dist/2020.js";
import addFormats from "ajv-formats";
import { describe, expect, it } from "vitest";

import type {
  Anomaly,
  DetectorProgress,
  IncidentEvent,
  IngestProgress,
  ParsedLogEvent,
} from "../ts/index.ts";

const CONTRACTS = join(import.meta.dirname, "..");

function readJson(path: string): unknown {
  return JSON.parse(readFileSync(path, "utf8"));
}

function topics(): string[] {
  return readdirSync(CONTRACTS)
    .filter((name) => name.endsWith(".schema.json"))
    .map((name) => name.replace(/\.schema\.json$/, ""))
    .sort();
}

function examples(topic: string, kind: "valid" | "invalid"): [string, unknown][] {
  const folder = join(CONTRACTS, "examples", topic, kind);
  return readdirSync(folder)
    .filter((name) => name.endsWith(".json"))
    .sort()
    .map((name) => [name.replace(/\.json$/, ""), readJson(join(folder, name))]);
}

function example(topic: string, name: string): unknown {
  return readJson(join(CONTRACTS, "examples", topic, "valid", `${name}.json`));
}

/** A validator for one topic. Strict: a keyword ajv does not know is an error in the
 * schema, not something to skip. Formats such as date-time are checked (ajv-formats). */
function validator<T>(topic: string): (message: unknown) => message is T {
  const ajv = new Ajv2020({ strict: true, allErrors: true });
  addFormats(ajv);
  return ajv.compile<T>(readJson(join(CONTRACTS, `${topic}.schema.json`)) as object);
}

it("has contracts", () => {
  expect(topics()).toEqual([
    "anomalies",
    "anomalies.progress",
    "events.live",
    "logs.parsed",
    "logs.parsed.progress",
  ]);
});

describe.each(topics())("%s", (topic) => {
  const validate = validator<unknown>(topic);

  it("has valid and invalid examples", () => {
    expect(examples(topic, "valid").length).toBeGreaterThan(0);
    expect(examples(topic, "invalid").length).toBeGreaterThan(0);
  });

  it.each(examples(topic, "valid"))("accepts %s", (_, message) => {
    expect(validate(message)).toBe(true);
  });

  it.each(examples(topic, "invalid"))("refuses %s", (_, message) => {
    expect(validate(message)).toBe(false);
  });
});

describe("ParsedLogEvent", () => {
  const isParsedLogEvent = validator<ParsedLogEvent>("logs.parsed");

  // What a reader does with a message. tsc (`task lint`) checks it against the generated
  // type, so a field renamed or retyped in the schema breaks the build here first.
  function line(event: ParsedLogEvent): string {
    const where = event.stream === "stderr" ? " (stderr)" : "";
    const trace = event.trace_id === null ? "no trace" : `trace ${event.trace_id.slice(0, 8)}`;
    return `${event.time} ${event.service} ${event.severity ?? "-"} #${event.template_id} ${event.message}${where}, ${trace}`;
  }

  it("narrows a valid message to the type", () => {
    const message = example("logs.parsed", "payment-failed");

    if (!isParsedLogEvent(message)) throw new Error("payment-failed should be valid");

    expect(line(message)).toBe(
      "2026-12-15T22:04:38.566000Z shop-orders error #20 payment failed, trace 3c7b6287",
    );
    expect(message.attributes["reason"]).toBe("timeout");
  });

  it("reads a line that was not JSON", () => {
    const message = example("logs.parsed", "not-json-line");

    if (!isParsedLogEvent(message)) throw new Error("not-json-line should be valid");

    expect(line(message)).toBe(
      "2026-12-15T22:05:20Z shop-payments - #23 panic: runtime error: index out of range [3] with length 3 (stderr), no trace",
    );
  });
});

describe("Anomaly", () => {
  const isAnomaly = validator<Anomaly>("anomalies");

  // What a reader such as the incident correlator does with a message (tsc checks it
  // against the generated type).
  function summary(anomaly: Anomaly): string {
    const what =
      anomaly.kind === "window"
        ? `score ${anomaly.score?.toFixed(1)} >= ${anomaly.threshold?.toFixed(1)}`
        : `trace ${anomaly.trace_id?.slice(0, 8)}, ${anomaly.keys?.length} keys`;
    const unseen = anomaly.unseen.map((u) => `${u.key} x${u.lines}`).join("; ");
    const version = anomaly.model_version === null ? "folder" : `v${anomaly.model_version}`;
    return `${anomaly.start} ${anomaly.services.join(">")} ${what} (${anomaly.model} ${version})${unseen ? `: ${unseen}` : ""}`;
  }

  it("narrows a window anomaly to the type", () => {
    const message = example("anomalies", "window-database-errors");

    if (!isAnomaly(message)) throw new Error("window-database-errors should be valid");

    expect(summary(message)).toBe(
      "2026-12-16T10:05:00Z shop-orders score 1898.5 >= 2.0 (shop_windows v2): shop-orders | error | database error x14; shop-orders | error | request completed | POST /orders 504 x13; shop-orders | error | request completed | GET /orders/{order_id} 504 x1",
    );
  });

  it("narrows a trace anomaly to the type", () => {
    const message = example("anomalies", "trace-database-error");

    if (!isAnomaly(message)) throw new Error("trace-database-error should be valid");

    expect(summary(message)).toMatch(
      /^2026-12-16T09:48:58.828000Z shop-storefront>shop-orders trace 003f2775, 5 keys \(shop_traces v1\)/,
    );
  });
});

describe("IngestProgress", () => {
  const isIngestProgress = validator<IngestProgress>("logs.parsed.progress");

  it("narrows a progress marker to the type", () => {
    const message = example("logs.parsed.progress", "after-a-batch");

    if (!isIngestProgress(message)) throw new Error("after-a-batch should be valid");
    expect(new Date(message.latest).toISOString()).toBe("2026-12-21T10:04:59.812Z");
  });
});

describe("DetectorProgress", () => {
  const isDetectorProgress = validator<DetectorProgress>("anomalies.progress");

  it("narrows a progress marker to the type", () => {
    const message = example("anomalies.progress", "after-a-minute");

    if (!isDetectorProgress(message)) throw new Error("after-a-minute should be valid");
    expect(new Date(message.judged_until).toISOString()).toBe("2026-12-21T10:03:55.250Z");
  });
});

describe("IncidentEvent", () => {
  const isIncidentEvent = validator<IncidentEvent>("events.live");

  // What a reader such as the dashboard does with a message (tsc checks it against the
  // generated type).
  function headline(event: IncidentEvent): string {
    const { incident } = event;
    const until = incident.resolved_at === null ? "open" : `resolved ${incident.resolved_at}`;
    return `#${event.event_id} ${event.kind} ${event.severity}: ${incident.services.join(", ")} (${incident.windows} minutes, ${incident.traces} requests; ${until})`;
  }

  it("narrows an opened incident to the type", () => {
    const message = example("events.live", "opened-orders-database-errors");

    if (!isIncidentEvent(message)) throw new Error("opened-orders-database-errors should be valid");

    expect(headline(message)).toBe("#41 opened major: shop-orders (1 minutes, 0 requests; open)");
  });

  it("narrows a resolved incident to the type", () => {
    const message = example("events.live", "resolved");

    if (!isIncidentEvent(message)) throw new Error("resolved should be valid");

    expect(headline(message)).toBe(
      "#43 resolved critical: shop-orders, shop-storefront (3 minutes, 14 requests; resolved 2026-12-16T10:10:20.118000Z)",
    );
  });
});
