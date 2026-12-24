import { screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import { at as time, problem, template, type Schemas } from "@/test/data";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";

/** The route, answering with `items`; returns the queries it was asked, as they come. */
function catalog(
  items: Schemas["Template"][],
  next: (asked: URLSearchParams) => string | null = () => null,
): URLSearchParams[] {
  const asked: URLSearchParams[] = [];
  server.use(
    http.get(at("/api/templates"), ({ request }) => {
      const query = new URL(request.url).searchParams;
      asked.push(query);
      return HttpResponse.json({
        since: query.get("since") ?? time(-1440),
        until: query.get("until") ?? time(0),
        items,
        next: next(query),
      } satisfies Schemas["TemplatePage"]);
    }),
  );
  return asked;
}

const SHOP = [
  template(1, { template: "request completed", lines: 699 }),
  template(2, { template: "payment <*> declined", lines: 300, updated_at: time(-60) }),
  template(3, { template: "orders failed to start", lines: 1, first_seen: time(-30) }),
];

/** The IDs in the list, from its first row. */
function listed(): (string | null)[] {
  const table = screen.getByRole("table", { name: "Log templates, with their lines in the span" });
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => within(row).getAllByRole("cell")[0]!.textContent);
}

describe("the Templates page", () => {
  it("lists the templates, the most lines first, with each one's share and when it was seen", async () => {
    catalog(SHOP);
    await renderAt("/templates");
    expect(await screen.findByText(/^3 templates, 1,000 lines from/)).toHaveTextContent(
      "3 templates, 1,000 lines from Dec 21, 2026, 09:30 to Dec 22, 2026, 09:30.",
    );
    expect(listed()).toEqual(["1", "2", "3"]);
    const declined = screen.getByText("declined").closest("tr")!;
    expect(within(declined).getByTitle("any text")).toHaveTextContent("<*>");
    expect(within(declined).getByRole("cell", { name: "30%" })).toBeInTheDocument();
    expect(within(declined).getByText("widened Dec 22, 2026, 08:30")).toBeInTheDocument();
    expect(screen.getAllByText(/^widened/)).toHaveLength(1);
  });

  it("names the newest template over its chart, whose table has the count at each new one", async () => {
    catalog(SHOP);
    const { user } = await renderAt("/templates");
    expect(
      await screen.findByText(/^3 templates\. The newest, “orders failed to start” \(3\), was/),
    ).toHaveTextContent("first seen Dec 22, 2026, 09:00.");
    await user.click(screen.getByRole("button", { name: "Table" }));
    const table = screen.getByRole("table", {
      name: "Templates known, by when each was first seen",
    });
    const rows = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => row.textContent);
    expect(rows).toEqual([
      "Dec 22, 09:303", // held to the span's end
      "Dec 22, 09:003",
      "Dec 21, 09:322",
      "Dec 21, 09:311",
    ]);
    await user.click(screen.getByRole("button", { name: "Chart" }));
    expect(table).not.toBeInTheDocument();
  });

  it("keeps its order and its find in the address", async () => {
    catalog(SHOP);
    const { router, user } = await renderAt("/templates");
    await user.click(await screen.findByRole("button", { name: "Newest first" }));
    expect(listed()).toEqual(["3", "2", "1"]);
    expect(router.state.location.search).toBe("?sort=newest");

    const find = screen.getByRole("searchbox", { name: /Find a template/ });
    await user.type(find, "Request");
    expect(listed()).toEqual(["1"]);
    expect(screen.getByText(/^1 of 3 templates, 1,000 lines/)).toBeInTheDocument();
    expect(router.state.location.search).toBe("?sort=newest&find=Request");
    await user.type(find, "s");
    expect(screen.getByText("No template has these words.")).toBeInTheDocument();
  });

  it("counts another span up to the same end, from the address too", async () => {
    const asked = catalog(SHOP);
    const { router, user } = await renderAt("/templates?span=7d");
    expect(await screen.findByRole("button", { name: "7 days" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await screen.findByText(/from Dec 15, 2026, 09:30 to Dec 22, 2026, 09:30\.$/);
    expect(asked.map((query) => query.get("since"))).toEqual([null, time(-7 * 1440)]);
    expect(asked[1]?.get("until")).toBe(time(0));

    await user.click(screen.getByRole("button", { name: "24 hours" }));
    expect(screen.getByText(/from Dec 21, 2026, 09:30/)).toBeInTheDocument();
    expect(router.state.location.search).toBe("");
    expect(asked).toHaveLength(2); // the day was read already
  });

  it("dims the list it has while it counts another span", async () => {
    catalog(SHOP);
    const { user } = await renderAt("/templates?span=1h");
    await screen.findByText(/from Dec 22, 2026, 08:30/);
    let answer: () => void = () => {};
    server.use(
      http.get(at("/api/templates"), async ({ request }) => {
        await new Promise<void>((resolve) => (answer = resolve));
        const query = new URL(request.url).searchParams;
        return HttpResponse.json({
          since: query.get("since")!,
          until: query.get("until")!,
          items: SHOP.slice(0, 1),
          next: null,
        } satisfies Schemas["TemplatePage"]);
      }),
    );
    await user.click(screen.getByRole("button", { name: "7 days" }));
    const list = screen.getByRole("table", { name: /^Log templates/ }).closest("[aria-busy]");
    await waitFor(() => expect(list).toHaveAttribute("aria-busy", "true"));
    expect(listed()).toHaveLength(3);
    answer();
    await waitFor(() => expect(listed()).toEqual(["1"]));
  });

  it("reads every page, and says so when there are more templates than it reads", async () => {
    const asked = catalog([template(1)], (query) => `${Number(query.get("cursor") ?? 0) + 1}`);
    await renderAt("/templates");
    expect(await screen.findByText(/The first 2,000 templates only\.$/)).toBeInTheDocument();
    expect(asked.map((query) => query.get("cursor"))).toEqual([
      null,
      ...Array.from({ length: 9 }, (_, i) => `${i + 1}`),
    ]);
  });

  it("says when the parser has learned none yet", async () => {
    catalog([]);
    await renderAt("/templates");
    expect(await screen.findByText(/^No template yet: the parser learns one/)).toBeInTheDocument();
    expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  });

  it("says what the API refused, and asks again on Try again", async () => {
    server.use(
      http.get(at("/api/templates"), () =>
        HttpResponse.json(problem(503, "platform-db is not answering."), { status: 503 }),
      ),
    );
    const { user } = await renderAt("/templates");
    expect(await screen.findByRole("alert")).toHaveTextContent("platform-db is not answering.");
    catalog(SHOP);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/^3 templates, 1,000 lines/)).toBeInTheDocument();
  });
});
