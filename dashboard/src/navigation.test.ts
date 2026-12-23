import { describe, expect, it } from "vitest";
import { APP, PAGES, documentTitle, titleIn } from "./navigation";

describe("the pages", () => {
  it("are never under /api, which nginx and Vite send to the API (ADR 0062)", () => {
    const paths = PAGES.map((page) => page.path);

    expect(paths.filter((path) => path === "/api" || path.startsWith("/api/"))).toEqual([]);
    expect(new Set(paths).size).toBe(paths.length);
  });
});

describe("the tab's title", () => {
  it("is the innermost page's, then the app's", () => {
    expect(documentTitle([undefined, undefined, "Incident"])).toBe(`Incident · ${APP}`);
    expect(documentTitle(["Incidents", "Incident", undefined])).toBe(`Incident · ${APP}`);
    expect(documentTitle([undefined])).toBe(APP);
    expect(documentTitle([])).toBe(APP);
  });

  it("is read from a route's handle, if it has one", () => {
    expect(titleIn({ title: "Models" })).toBe("Models");
    for (const none of [undefined, null, "Models", {}, { title: 3 }]) {
      expect(titleIn(none)).toBeUndefined();
    }
  });
});
