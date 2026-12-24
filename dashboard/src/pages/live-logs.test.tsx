import { screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { framedExamples } from "@/test/contracts";
import { health, logLine, problem, type Schemas } from "@/test/data";
import { liveFeed } from "@/test/live";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";

/** A line a second; the second has a trace. */
function line(n: number): Schemas["LogLine"] {
  return logLine(n, { trace_id: n === 2 ? "ab".repeat(16) : null });
}

function logs(count: number) {
  const asked: URLSearchParams[] = [];
  server.use(
    http.get(at("/api/health"), () => HttpResponse.json(health())),
    http.get(at("/api/logs"), ({ request }) => {
      asked.push(new URL(request.url).searchParams);
      // The API answers the newest first.
      return HttpResponse.json({
        items: Array.from({ length: count }, (_, i) => line(count - i)),
        next: null,
      });
    }),
  );
  return { ...liveFeed(), asked };
}

/** A line as the live feed sends it. */
const arriving = (n: number) => ({
  type: "log",
  data: { ...line(n), template: "request <*> completed", stream: "stdout" },
});

// The list is drawn only where it shows (@tanstack/react-virtual), which it measures: its
// box by clientHeight, each line by offsetHeight. jsdom lays nothing out, so they are given.
const SIZES = [
  [Element.prototype, "clientHeight", 600],
  [Element.prototype, "clientWidth", 800],
  [HTMLElement.prototype, "offsetHeight", 32],
  [HTMLElement.prototype, "offsetWidth", 800],
] as const;
const kept = SIZES.map(([proto, key]) => Object.getOwnPropertyDescriptor(proto, key));
beforeAll(() => {
  for (const [proto, key, px] of SIZES)
    Object.defineProperty(proto, key, { configurable: true, get: () => px });
});
afterAll(() => {
  SIZES.forEach(([proto, key], i) => Object.defineProperty(proto, key, kept[i]!));
});

describe("Live Logs", () => {
  it("shows the newest lines, oldest first, and goes live", async () => {
    const feed = logs(3);
    await renderAt("/logs");
    const list = await screen.findByRole("log", { name: "Log lines, oldest first" });
    await within(list).findByText("request 3 completed");
    const messages = within(list)
      .getAllByText(/^request \d completed$/)
      .map((el) => el.textContent);
    expect(messages).toEqual(["request 1 completed", "request 2 completed", "request 3 completed"]);
    expect(await screen.findByText("Live")).toBeInTheDocument();
    expect(feed.received.map((m) => m["type"])).toEqual(["auth", "subscribe"]);
  });

  it("is one Tab stop: its lines are reached with the arrow keys, Home and End", async () => {
    logs(5);
    const { user } = await renderAt("/logs");
    const list = await screen.findByRole("log");
    await within(list).findByText("request 5 completed");
    for (const button of within(list).getAllByRole("button"))
      expect(button).toHaveAttribute("tabindex", "-1");
    expect(list).toHaveAttribute("tabindex", "0");
    expect(list).toHaveAccessibleDescription(/↑ and ↓ move between the lines/);

    list.focus();
    const at = () => document.activeElement?.closest("[data-index]")?.getAttribute("data-index");
    await user.keyboard("{ArrowDown}");
    expect(at()).toBe("0");
    expect(await screen.findByRole("button", { name: /Resume/ })).toBeInTheDocument(); // paused
    await user.keyboard("{ArrowDown}{ArrowDown}");
    expect(at()).toBe("2");
    await user.keyboard("{ArrowUp}");
    expect(at()).toBe("1");
    await user.keyboard("{End}");
    expect(at()).toBe("4");
    await user.keyboard("{ArrowDown}"); // nowhere past the last
    expect(at()).toBe("4");
    await user.keyboard("{Home}");
    expect(at()).toBe("0");
  });

  it("draws every line the contract allows, as the live feed sends it (ADR 0078)", async () => {
    const feed = logs(1);
    await renderAt("/logs");
    const list = await screen.findByRole("log", { name: "Log lines, oldest first" });
    expect(await screen.findByText("Live")).toBeInTheDocument();

    const sent = framedExamples().filter((e) => e.frame.type === "log");
    for (const { frame } of sent) feed.send(frame);

    for (const { frame } of sent) {
      if (frame.type !== "log") continue;
      const line = (await within(list).findAllByText(frame.data.message))[0]!;
      // A time or a field it could not read would show as one of these.
      expect(line.closest("[data-index]")).not.toHaveTextContent(/NaN|Invalid|undefined/);
    }
  });

  it("opens a line on Enter, with its trace's link, and Escape goes back to the list", async () => {
    logs(3);
    const { user } = await renderAt("/logs");
    const list = await screen.findByRole("log");
    await within(list).findByText("request 2 completed");
    list.focus();
    await user.keyboard("{ArrowDown}{ArrowDown}{Enter}");
    expect(document.activeElement).toHaveAttribute("aria-expanded", "true");
    const trace = within(list).getByRole("link", {
      name: "Every line of this trace, in every service",
    });
    expect(trace).toHaveAttribute("href", `/traces/${"ab".repeat(16)}`);
    await user.keyboard("{Escape}");
    expect(list).toHaveFocus();
  });

  it("holds the new lines while it is paused, counted, and shows them on Resume", async () => {
    const feed = logs(1);
    const { user } = await renderAt("/logs");
    const list = await screen.findByRole("log");
    await within(list).findByText("request 1 completed");
    await user.click(screen.getByRole("button", { name: "Pause" }));
    expect(screen.getByText("Paused")).toBeInTheDocument();
    feed.send(arriving(5));
    const resume = await screen.findByRole("button", { name: "Resume (1 new)" });
    expect(within(list).queryByText("request 5 completed")).not.toBeInTheDocument();
    await user.click(resume);
    expect(await within(list).findByText("request 5 completed")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pause" })).toBeInTheDocument();
  });

  it("asks the API and the feed for the levels and the service picked, and finds text itself", async () => {
    const feed = logs(2);
    const { router, user } = await renderAt("/logs");
    const list = await screen.findByRole("log");
    await within(list).findByText("request 2 completed");
    await user.type(screen.getByRole("searchbox", { name: "Find in these lines" }), "t 1");
    expect(within(list).queryByText("request 2 completed")).not.toBeInTheDocument();
    expect(within(list).getByText("request 1 completed")).toBeInTheDocument();
    expect(feed.asked).toHaveLength(1);

    await user.click(screen.getByRole("button", { name: "error" }));
    await user.click(screen.getByRole("button", { name: "warn" }));
    await user.click(screen.getByRole("button", { name: "orders" }));
    expect(router.state.location.search).toBe(
      "?service=shop-orders&level=warn&level=error&find=t+1",
    );
    const channels = { logs: { service: ["shop-orders"], severity: ["warn", "error"] } };
    await expect.poll(() => feed.received.at(-1)).toMatchObject({ type: "subscribe", channels });
    await expect.poll(() => feed.asked.at(-1)?.getAll("severity")).toEqual(["warn", "error"]);
    expect(feed.asked.at(-1)?.get("service")).toBe("shop-orders");
    // The lines at info that this API answers all the same are not shown.
    expect(await within(list).findByText("No line here has that text.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "warn" }));
    expect(screen.getByRole("button", { name: "warn" })).toHaveAttribute("aria-pressed", "false");
  });

  it("fetches the lines the feed says it missed: those since the newest it has", async () => {
    const feed = logs(3);
    await renderAt("/logs");
    await within(await screen.findByRole("log")).findByText("request 3 completed");
    expect(feed.asked.map((query) => query.get("since"))).toEqual([null]);
    feed.send({ type: "missed", count: 40 });
    await expect.poll(() => feed.asked.at(1)?.get("since")).toBe(line(3).time);
  });

  it("says when the history could not be read, until the note is dismissed", async () => {
    logs(0);
    server.use(
      http.get(at("/api/logs"), () =>
        HttpResponse.json(problem(503, "platform-db is not answering"), { status: 503 }),
      ),
    );
    const { user } = await renderAt("/logs");
    const note = "The history could not be read: platform-db is not answering.";
    expect(await screen.findByText(note)).toBeInTheDocument();
    expect(await screen.findByText(/^No lines yet\./)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(note)).not.toBeInTheDocument();
  });
});
