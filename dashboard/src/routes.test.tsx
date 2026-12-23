import { matchRoutes } from "react-router";
import { describe, expect, it } from "vitest";
import { APP, PAGES, documentTitle, titleIn } from "@/navigation";
import { routes } from "./routes";

/** The tab's title at `path`, as the layout works it out from the routes it matches. */
function titleAt(path: string): string {
  return documentTitle(
    (matchRoutes(routes, path) ?? []).map((match) => titleIn(match.route.handle)),
  );
}

describe("the routes", () => {
  it.each(PAGES)("name $path's tab as the sidebar names it", ({ path, title }) => {
    expect(titleAt(path)).toBe(`${title} · ${APP}`);
  });

  it("name a trace's, an incident's and a missing page's tabs", () => {
    expect(titleAt("/traces/4bf92f3577b34da6a3ce929d0e0e4736")).toBe(`Trace · ${APP}`);
    expect(titleAt("/incidents/6f1c2a52-0d3e-4b7a-9c1f-2e8d4a6b7c90")).toBe(`Incident · ${APP}`);
    expect(titleAt("/nowhere")).toBe(`No such page · ${APP}`);
  });
});
