import { screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { T0, at } from "@/test/data";
import { renderAt } from "@/test/render";
import { recording } from "@/test/recording";
import { install, keepFresh, keepPlace } from "./install";
import { Player } from "./player";

const { now } = Date;
beforeEach(() => {
  // Its own copies, which it may replace, as on a page: MSW's cannot be (setup.ts).
  vi.stubGlobal("fetch", globalThis.fetch);
  vi.stubGlobal("WebSocket", globalThis.WebSocket);
});
afterEach(() => {
  vi.unstubAllGlobals();
  Date.now = now;
  sessionStorage.clear();
});

describe("the dashboard on a recording", () => {
  let player: Player;
  beforeEach(() => {
    const made = recording();
    player = new Player(made, () => 0);
    install(made, player);
  });

  it.each([
    ["/", "Overview"],
    ["/logs", "Live Logs"],
    ["/incidents", "Incidents"],
    ["/templates", "Templates"],
    ["/models", "Models"],
    ["/chaos", "Chaos Lab"],
    [`/incidents/${"2".padStart(32, "0")}`, "Incident"],
  ])("draws %s, and nothing on it is refused", async (path, title) => {
    await renderAt(path);
    const main = screen.getByRole("main");
    expect(await within(main).findByRole("heading", { level: 1, name: title })).toBeVisible();
    // Every request is answered at once; what is left are the page's own steps.
    await vi.waitFor(() => expect(main).not.toHaveTextContent(/Reading/));
    expect(main).not.toHaveTextContent(/plays back a recording|cannot be reached|not found/i);
  });

  it("starts the outage from the Chaos Lab, and finds it", async () => {
    const { user } = await renderAt("/chaos");
    await user.click(await screen.findByRole("button", { name: /Start/ }));
    expect(await screen.findByText("Watching")).toBeVisible();
    expect(player.now()).toBe(Date.parse(at(2 + 2 / 60)));
  });

  it("shows the recording's day", async () => {
    await renderAt("/");
    expect(await screen.findByText(/Dec 22, 2026/)).toBeVisible();
    expect(Date.now()).toBe(T0);
  });
});

describe("what is not the API's", () => {
  it("is still asked for on the internet", async () => {
    const asked: string[] = [];
    const browser = {
      fetch: (input: RequestInfo | URL) => {
        asked.push((input as Request).url);
        return Promise.resolve(new Response("real"));
      },
      WebSocket: globalThis.WebSocket,
      Date: { now: () => 0 },
    };
    const made = recording();
    install(made, new Player(made, () => 0), browser, "http://here");
    const text = async (input: string | URL) => (await browser.fetch(input)).text();
    expect(await text("http://here/assets/overview.js")).toBe("real");
    expect(await text(new URL("http://elsewhere/api/health"))).toBe("real");
    expect(await text("http://here/api/health")).toContain("services");
    expect(asked).toEqual(["http://here/assets/overview.js", "http://elsewhere/api/health"]);
    expect(browser.Date.now()).toBe(T0);
  });
});

describe("a reload", () => {
  const made = recording();
  const loaded = () => {
    const player = new Player(made, () => 0);
    keepPlace(player, made);
    return player;
  };

  it("goes on where the tab was", () => {
    const first = loaded();
    expect(first.now()).toBe(T0);
    first.jump(T0 + 200_000);
    window.dispatchEvent(new Event("pagehide"));
    expect(loaded().now()).toBe(T0 + 200_000);
  });

  it("starts anew with another recording", () => {
    sessionStorage.setItem("replay", `${at(-60)} ${T0 + 200_000}`);
    expect(loaded().now()).toBe(T0);
    sessionStorage.setItem("replay", `${made.start} soon`);
    expect(loaded().now()).toBe(T0);
  });

  it("works where nothing may be stored", () => {
    const refuses = {
      get sessionStorage(): Storage {
        throw new DOMException("refused", "SecurityError");
      },
      addEventListener: (_: string, leave: () => void) => leave(),
    } as unknown as Window;
    const player = new Player(made, () => 0);
    expect(() => keepPlace(player, made, refuses)).not.toThrow();
    expect(player.now()).toBe(T0);
  });
});

describe("the page's own questions", () => {
  it("are asked again every five seconds, and after a jump", () => {
    vi.useFakeTimers();
    const asked = vi.fn();
    window.addEventListener("visibilitychange", asked);
    try {
      const player = new Player(recording(), () => 0);
      keepFresh(player);
      vi.advanceTimersByTime(10_000);
      expect(asked).toHaveBeenCalledTimes(2);
      player.jump(T0 + 1);
      expect(asked).toHaveBeenCalledTimes(3);
    } finally {
      window.removeEventListener("visibilitychange", asked);
      vi.useRealTimers();
    }
  });
});
