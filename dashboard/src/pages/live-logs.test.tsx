import { screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { framedExamples } from "@/test/contracts";
import { at as time, health, type Schemas } from "@/test/data";
import { liveFeed } from "@/test/live";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";

function line(n: number, fields: Partial<Schemas["LogLine"]> = {}): Schemas["LogLine"] {
  return {
    time: time(n / 60),
    event_id: `e${n}`,
    service: "shop-storefront",
    severity: "info",
    template_id: 1,
    message: `request ${n} completed`,
    attributes: {},
    trace_id: n === 2 ? "ab".repeat(16) : null,
    span_id: null,
    ...fields,
  };
}

function logs(count: number) {
  server.use(
    http.get(at("/api/health"), () => HttpResponse.json(health())),
    http.get(at("/api/logs"), () =>
      // The API answers the newest first.
      HttpResponse.json({
        items: Array.from({ length: count }, (_, i) => line(count - i)),
        next: null,
      }),
    ),
  );
  return liveFeed();
}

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
});
