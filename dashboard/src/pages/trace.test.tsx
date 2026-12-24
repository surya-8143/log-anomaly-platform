import { screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import { logLine, problem, type Schemas } from "@/test/data";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";
import { HISTORY } from "./live-logs-data";

const ID = "4bf92f3577b34da6a3ce929d0e0e4736";

/** The logs route, answering with each page in turn; returns the queries it was asked. */
function logs(...pages: Schemas["LogPage"][]): URLSearchParams[] {
  const asked: URLSearchParams[] = [];
  server.use(
    http.get(at("/api/logs"), ({ request }) => {
      asked.push(new URL(request.url).searchParams);
      return HttpResponse.json(pages[Math.min(asked.length, pages.length) - 1]!);
    }),
  );
  return asked;
}

const line = (n: number, fields: Partial<Schemas["LogLine"]> = {}) =>
  logLine(n, { trace_id: ID, ...fields });

/** The trace's lines as the page draws them, each its cells' words. */
async function drawn(): Promise<(string | null)[][]> {
  const table = await screen.findByRole("table", { name: "The trace's lines, from its first" });
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    );
}

describe("a trace's page", () => {
  it("shows one request's lines in every service, each by its time from the first", async () => {
    const asked = logs({
      items: [
        line(1, { message: "checkout started", span_id: "00f067aa0ba902b7" }),
        line(1.25, { service: "shop-orders", severity: "error", message: "order failed" }),
        line(2.5, { severity: null, message: "not JSON" }),
      ],
      next: null,
    });
    await renderAt(`/traces/${ID}`);
    expect(await drawn()).toEqual([
      ["+0 ms", "storefront", "info", "checkout started", "00f067aa0ba902b7"],
      ["+250 ms", "orders", "error", "order failed", "none"],
      ["+1.5 s", "storefront", "none", "not JSON", "none"],
    ]);
    expect(screen.getByText("1.5 s from first line to last")).toBeInTheDocument();
    expect(screen.getByText("3 lines")).toBeInTheDocument();
    expect(screen.getByText("1 error")).toBeInTheDocument();
    const services = screen.getByRole("listitem", { name: "Services" });
    expect(services).toHaveTextContent("storefrontorders");
    expect(asked.map((query) => Object.fromEntries(query))).toEqual([
      { trace_id: ID, order: "oldest", limit: `${HISTORY}` },
    ]);
    const back = within(screen.getByRole("main")).getByRole("link", { name: "Live Logs" });
    expect(back).toHaveAttribute("href", "/logs");
  });

  it("counts one line, and says when none was an error", async () => {
    logs({ items: [line(1)], next: null });
    await renderAt(`/traces/${ID}`);
    expect(await screen.findByText("1 line")).toBeInTheDocument();
    expect(screen.getByText("No errors")).toBeInTheDocument();
  });

  it("reads a long trace page by page, and adds up what it has so far", async () => {
    const fatal = { severity: "fatal" };
    const asked = logs(
      { items: [line(1), line(2, fatal)], next: "c1" },
      { items: [line(3, fatal)], next: null },
    );
    const { user } = await renderAt(`/traces/${ID}`);
    expect(await screen.findByText("2 lines so far")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: `The next ${HISTORY} lines` }));
    expect(await screen.findByText("3 lines")).toBeInTheDocument();
    expect(screen.getByText("2 errors")).toBeInTheDocument();
    expect(await drawn()).toHaveLength(3);
    expect(asked.at(-1)?.get("cursor")).toBe("c1");
    expect(screen.queryByRole("button", { name: /The next/ })).not.toBeInTheDocument();
  });

  it("says when no line has the trace", async () => {
    logs({ items: [], next: null });
    await renderAt(`/traces/${ID}`);
    expect(await screen.findByText(/^No line has this trace\./)).toBeInTheDocument();
  });

  it("asks the API nothing for what is no trace ID", async () => {
    const asked = logs({ items: [], next: null });
    const { queries } = await renderAt("/traces/not-a-trace");
    expect(screen.getByRole("alert")).toHaveTextContent("That is not a trace ID");
    expect(queries.isFetching()).toBe(0); // none sent, nor on its way
    expect(asked).toEqual([]);
  });

  it("says what the API refused", async () => {
    server.use(
      http.get(at("/api/logs"), () =>
        HttpResponse.json(problem(503, "platform-db is not answering."), { status: 503 }),
      ),
    );
    await renderAt(`/traces/${ID}`);
    expect(await screen.findByRole("alert")).toHaveTextContent("platform-db is not answering.");
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});
