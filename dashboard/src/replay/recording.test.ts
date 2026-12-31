import { describe, expect, it } from "vitest";
import { recording } from "@/test/recording";
import { fromFile, micros, pack, toFile, unpack, written } from "./recording";

const START = "2026-12-22T04:00:00Z";
const kept = (value: object) => JSON.parse(JSON.stringify(value)) as object;

describe("a time", () => {
  it("is read to the microsecond and written as the API writes it", () => {
    for (const text of [
      "2026-12-22T04:00:00Z",
      "2026-12-22T04:00:00.000001Z",
      "2026-12-22T04:00:00.120000Z",
      "2026-12-22T03:59:59.999999Z",
    ])
      expect(written(micros(text) ?? 0)).toBe(text);
    expect(micros("2026-12-22T04:00:00.000001Z")).toBe((micros(START) ?? 0) + 1);
  });

  it("may be JavaScript's own, with milliseconds", () => {
    expect(micros("2026-12-22T04:00:00.250Z")).toBe((micros(START) ?? 0) + 250_000);
  });

  it("is not every text or number", () => {
    for (const other of ["", "04:00", "2026-12-22", "2026-12-22T04:00:00+05:30", 5, null])
      expect(micros(other)).toBeNull();
    expect(micros("2026-13-45T99:00:00Z")).toBeNull();
  });
});

describe("rows as columns", () => {
  const same = (rows: object[]) => unpack(pack(rows, START), START);

  it("come back as they were, whatever is in them", () => {
    const rows = [
      { at: "2026-12-22T04:00:01.000500Z", n: 1.25, name: "a", on: true, deep: { x: [1, null] } },
      { at: "2026-12-22T03:59:00Z", n: 0, name: "", on: false, deep: {} },
      { at: null, n: -3, name: "2026-12-22T04:00:00Z", on: true, deep: null },
    ];
    expect(same(rows)).toEqual(rows);
  });

  it("write a time as a number, and what comes back often once", () => {
    const rows = Array.from({ length: 50 }, (_, i) => ({
      time: `2026-12-22T04:00:${String(i).padStart(2, "0")}Z`,
      service: i % 2 === 0 ? "shop-storefront" : "shop-orders",
      id: `id-${i}`,
    }));
    const [group] = pack(rows, START);
    expect(group?.times).toEqual(["time"]);
    expect(group?.few).toEqual({ service: ["shop-storefront", "shop-orders"] });
    expect(group?.rows[3]).toEqual([3_000_000, 1, "id-3"]);
    expect(same(rows)).toEqual(rows);
  });

  it("leave a time alone that the API would write otherwise", () => {
    const rows = [{ at: "2026-12-22T04:00:00.250Z" }, { at: "2026-12-22T04:00:01Z" }];
    expect(pack(rows, START)[0]?.times).toEqual([]);
    expect(same(rows)).toEqual(rows);
  });

  it("are grouped by their fields, since not every line has the same", () => {
    const rows = [{ a: 1 }, { a: 2, b: null }, { a: 3 }];
    expect(pack(rows, START).map((group) => group.names)).toEqual([["a"], ["a", "b"]]);
    expect(same(rows)).toEqual([{ a: 1 }, { a: 3 }, { a: 2, b: null }]);
    expect(pack([], START)).toEqual([]);
  });

  it("need a start that is a time", () => {
    expect(() => pack([], "yesterday")).toThrow("not a time");
  });
});

describe("a recording", () => {
  it("is read as it was written", () => {
    const made = recording();
    expect(fromFile(JSON.parse(JSON.stringify(toFile(made))))).toEqual(kept(made));
  });

  it("keeps a line's own fields apart from the line's", () => {
    const [first] = recording().lines;
    if (first === undefined) throw new Error("no line");
    const [at, line] = first;
    const odd = { ...line, attributes: { service: "x", ".dot": 1, "@": 2, trace_id: null } };
    const made = recording({ lines: [[at, odd]] });
    expect(fromFile(toFile(made)).lines).toEqual([[at, odd]]);
  });

  it("does not lose the order of an answer's items", () => {
    const answers = { mixed: [[START, { items: [{ a: 1 }, { b: 1 }] }] as const] };
    expect(() => toFile(recording({ answers }))).toThrow("mixed: items differ");
  });
});
