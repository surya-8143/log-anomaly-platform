import { act, screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import { moment } from "@/charts/format";
import { health, incident, problem } from "@/test/data";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";

/**
 * When incident `n` began, as the list writes it: in the reader's own way, so "22 Dec 2026,
 * 09:20" on this laptop and "Dec 22, 2026, 09:20" in CI (en-US).
 */
const began = (n: number) => moment(new Date(incident(n).started_at));

/** The list's answers, in turn; each request's query is kept. */
function incidents(...answers: (() => Response)[]) {
  const asked: URLSearchParams[] = [];
  server.use(
    http.get(at("/api/health"), () => HttpResponse.json(health())),
    http.get(at("/api/incidents"), ({ request }) => {
      asked.push(new URL(request.url).searchParams);
      const answer = answers[Math.min(asked.length, answers.length) - 1];
      return answer?.() ?? HttpResponse.error();
    }),
  );
  return asked;
}
const page =
  (items: ReturnType<typeof incident>[], next: string | null = null) =>
  () =>
    HttpResponse.json({ items, next });

describe("the Incidents page", () => {
  it("lists the incidents, each linked to its page, with its severity and services", async () => {
    incidents(page([incident(1, { severity: "critical" }), incident(2)]));
    await renderAt("/incidents");
    const table = await screen.findByRole("table", { name: "Incidents, the newest first" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByRole("link", { name: began(1) })).toHaveAttribute(
      "href",
      `/incidents/${incident(1).incident_id}`,
    );
    expect(within(rows[0]!).getByText("critical")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("storefront")).toBeInTheDocument();
  });

  it("keeps its filter in the address, and asks the API for it", async () => {
    const asked = incidents(page([incident(1)]), page([incident(1, { status: "open" })]));
    const { router, user } = await renderAt("/incidents");
    await screen.findByRole("table");
    // "open", drawn capitalized: its name is the word itself.
    await user.click(screen.getByRole("button", { name: "open" }));
    await screen.findByText("open", { selector: "td" });
    expect(router.state.location.search).toBe("?status=open");
    expect(asked.at(-1)?.get("status")).toBe("open");
    expect(screen.getByRole("button", { name: "open" })).toHaveAttribute("aria-pressed", "true");
  });

  it("filters by severity and service together, and Show all lets everything through", async () => {
    const asked = incidents(page([incident(1)]));
    const { router, user } = await renderAt("/incidents");
    await screen.findByRole("table");
    expect(screen.queryByRole("button", { name: "Show all" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "critical" }));
    await user.click(await screen.findByRole("button", { name: "orders" }));
    expect(router.state.location.search).toBe("?severity=critical&service=shop-orders");
    await expect.poll(() => asked.at(-1)?.get("service")).toBe("shop-orders");
    expect(asked.at(-1)?.get("severity")).toBe("critical");
    await user.click(screen.getByRole("button", { name: "Show all" }));
    expect(router.state.location.search).toBe("");
  });

  it("says when there is none, and when none matches the filter", async () => {
    incidents(page([]));
    await renderAt("/incidents");
    expect(
      await screen.findByText("No incident yet: one opens when the detector finds an anomaly."),
    ).toBeInTheDocument();

    incidents(page([]));
    await renderAt("/incidents?severity=critical");
    expect(await screen.findByText("No incident matches this filter.")).toBeInTheDocument();
  });

  it("says what the API refused, and asks again on Try again", async () => {
    incidents(
      () => HttpResponse.json(problem(503, "platform-db is not answering."), { status: 503 }),
      page([incident(1)]),
    );
    const { user } = await renderAt("/incidents");
    expect(await screen.findByRole("alert")).toHaveTextContent("platform-db is not answering.");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("table")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the list when a refresh fails, with a note", async () => {
    incidents(page([incident(1)]), () => HttpResponse.error());
    const { queries } = await renderAt("/incidents");
    await screen.findByRole("table");
    await act(() => queries.refetchQueries({ queryKey: ["incidents"] }));
    expect(
      await screen.findByText(/Shown as the API answered at .*: asking again failed\./),
    ).toBeInTheDocument();
    expect(screen.getByText("The API cannot be reached.")).toBeInTheDocument();
    expect(screen.getByRole("table")).toBeInTheDocument();
  });

  it("reads the next page on its button, which keeps the focus", async () => {
    const asked = incidents(page([incident(1)], "c1"), page([incident(2)]));
    const { user } = await renderAt("/incidents");
    const more = await screen.findByRole("button", { name: "The next 50 incidents" });
    await user.click(more);
    expect(await screen.findByRole("link", { name: began(2) })).toBeInTheDocument();
    expect(asked.at(-1)?.get("cursor")).toBe("c1");
    expect(screen.queryByRole("button", { name: /The next/ })).not.toBeInTheDocument();
  });
});
