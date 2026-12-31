import { describe, expect, it } from "vitest";
import { bin, detail } from "@/test/recording";
import { logLine } from "@/test/data";
import { inRows, privateIn, rounded, traceIds } from "./checks";

describe("what must not be published", () => {
  it.each([
    ["a folder of this computer", { source: "C:\\Users\\somebody\\models" }],
    ["a folder of this computer", { source: "/home/somebody/models" }],
    ["an e-mail address", { user: "somebody@example.org" }],
    ["a token", { header: `ey${"Jhbg".repeat(4)}` }],
    ["a token", { header: "Bearer x" }],
    ["a webhook", { url: "https://discord.example/api/webhooks/1/x" }],
    ["an address with a password", { url: "postgresql://platform:x@platform-db/platform" }],
    ["a password or a secret", { DB_PASSWORD: "x" }],
    ["an address in a home or office network", { host: "192.168.1.20" }],
    ["an address in a home or office network", { host: "10.0.0.7" }],
  ])("%s is found", (what, value) => {
    expect(privateIn(JSON.stringify(value))).toContain(what);
  });

  it("is not what the shop's lines and the models have", () => {
    const usual = {
      detail: 'connection to server at "172.24.0.15", port 5433 failed: Connection refused',
      route: "/products/:productId",
      version: "10.1.0",
      alias: "models:/hdfs_v1_detector@champion.",
      text: "The user's token count, webhook and home are words.",
    };
    expect(privateIn(JSON.stringify(usual))).toEqual([]);
  });
});

describe("the file's text", () => {
  it("has a row a line, and is the same file", () => {
    const file = { lines: [{ names: ["a"], rows: [[1], [2]] }] };
    const text = inRows(file);
    expect(text.split("\n")).toHaveLength(4);
    expect(JSON.parse(text)).toEqual(file);
  });

  it("is left in one line when a text would break", () => {
    const file = { rows: [["a],[b"], ["c"]] };
    expect(JSON.parse(inRows(file))).toEqual(file);
  });
});

describe("what the recorder keeps", () => {
  it("is a score with six figures, and the rest of the bin as it is", () => {
    const given = {
      ...bin(0, "shop-orders"),
      score: 13.810784052960491,
      threshold: 4.287898187890498,
    };
    expect(rounded(given)).toEqual({ ...given, score: 13.8108 });
    expect(rounded({ ...given, score: 0 }).score).toBe(0);
  });

  it("is each trace that an incident's page links to, once", () => {
    const anomalies = [{ trace_id: "b" }, { trace_id: null }] as ReturnType<
      typeof detail
    >["anomalies"];
    const lines = [logLine(1, { trace_id: "c" }), logLine(2, { trace_id: "a" }), logLine(3)];
    expect(
      traceIds(detail({ sample_traces: ["a"], anomalies, sample_logs: lines, error_logs: lines })),
    ).toEqual(["a", "b", "c"]);
  });
});
