import { describe, expect, it } from "vitest";
import { PAGES } from "./navigation";

describe("the pages", () => {
  it("are never under /api, which nginx and Vite send to the API (ADR 0062)", () => {
    const paths = PAGES.map((page) => page.path);

    expect(paths.filter((path) => path === "/api" || path.startsWith("/api/"))).toEqual([]);
    expect(new Set(paths).size).toBe(paths.length);
  });
});
