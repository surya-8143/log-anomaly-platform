import { describe, expect, it } from "vitest";

import { HISTORY, ROUTES, idsOf, routeOf, usable, type Found } from "../src/api-data.ts";

const FOUND: Found = { traceIds: ["aa11", "bb22"], incidentIds: ["inc-1"] };
const NONE: Found = { traceIds: [], incidentIds: [] };

const pathOf = (name: string, found: Found, n = 0): string | null => {
  const route = ROUTES.find((r) => r.name === name);
  if (route === undefined) throw new Error(name);
  return route.path(found, n);
};

describe("the routes", () => {
  it("are the dashboard's reads, each named once", () => {
    const names = ROUTES.map((route) => route.name);
    expect(new Set(names).size).toBe(names.length);
    for (const route of ROUTES) expect(route.path(FOUND, 0)).toMatch(/^\/api\//);
  });

  it("ask for a page of history as the dashboard does", () => {
    expect(pathOf("logs", NONE)).toBe(`/api/logs?limit=${HISTORY}`);
    expect(pathOf("logs_rare_word", NONE)).toBe(`/api/logs?q=declined&limit=${HISTORY}`);
  });

  it("go through the IDs found, one request after another", () => {
    expect(pathOf("logs_of_a_trace", FOUND, 0)).toBe(
      `/api/logs?trace_id=aa11&order=oldest&limit=${HISTORY}`,
    );
    expect(pathOf("logs_of_a_trace", FOUND, 1)).toContain("trace_id=bb22");
    expect(pathOf("logs_of_a_trace", FOUND, 2)).toContain("trace_id=aa11");
    expect(pathOf("incident", FOUND, 5)).toBe("/api/incidents/inc-1");
  });

  it("put an ID into the path safely", () => {
    expect(pathOf("incident", { traceIds: [], incidentIds: ["a/b c"] })).toBe(
      "/api/incidents/a%2Fb%20c",
    );
  });

  it("that need an ID none has are left out", () => {
    const names = usable(NONE);
    expect(names).not.toContain("logs_of_a_trace");
    expect(names).not.toContain("incident");
    expect(names).toContain("health");
    expect(usable(FOUND)).toEqual(ROUTES.map((route) => route.name));
  });
});

describe("routeOf", () => {
  it("takes each route in turn, so each gets the same share", () => {
    const names = ["health", "logs", "drift"];
    const asked = Array.from({ length: 9 }, (_, n) => routeOf(n, names).name);
    expect(asked).toEqual([...names, ...names, ...names]);
  });

  it("refuses a name it does not know", () => {
    expect(() => routeOf(0, ["nope"])).toThrow("no route nope");
  });
});

describe("idsOf", () => {
  it("keeps each ID once, in order, and skips the missing and empty", () => {
    const items = [
      { trace_id: "b" },
      { trace_id: null },
      { trace_id: "a" },
      { trace_id: "b" },
      { trace_id: "" },
      {},
    ];
    expect(idsOf(items, "trace_id")).toEqual(["b", "a"]);
  });
});
