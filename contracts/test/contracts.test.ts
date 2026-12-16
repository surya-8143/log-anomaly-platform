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

import type { ParsedLogEvent } from "../ts/index.ts";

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
  expect(topics()).toContain("logs.parsed");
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
