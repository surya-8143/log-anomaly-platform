import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  LiveFeed,
  liveUrl,
  type Channels,
  type Connection,
  type Frame,
  type Handlers,
  type LiveStatus,
  type Open,
} from "./socket";

const MINUTE = 60_000;
const LOGS: Channels = { logs: { service: ["shop-orders"] } };

/** One socket, as the feed sees it; the test plays the API's side. */
class FakeSocket implements Connection {
  readonly sent: Record<string, unknown>[] = [];
  closedWith: number | undefined;

  readonly #handlers: Handlers;

  constructor(handlers: Handlers) {
    this.#handlers = handlers;
  }

  send(text: string): void {
    this.sent.push(JSON.parse(text) as Record<string, unknown>);
  }

  close(code?: number): void {
    this.closedWith = code;
  }

  open(): void {
    this.#handlers.opened();
  }

  say(message: object | string): void {
    this.#handlers.received(typeof message === "string" ? message : JSON.stringify(message));
  }

  end(code: number): void {
    this.#handlers.closed(code);
  }

  /** Opened, signed in for `minutes`, subscribed. */
  live(minutes = 15): void {
    this.open();
    this.say({ type: "ready", expires_at: new Date(Date.now() + minutes * MINUTE).toISOString() });
    this.say({ type: "subscribed", channels: {} });
  }
}

function setUp(channels: Channels = LOGS) {
  const sockets: FakeSocket[] = [];
  const open: Open = (_url, handlers) => {
    const socket = new FakeSocket(handlers);
    sockets.push(socket);
    return socket;
  };
  let token: string | null = "token-1";
  let next = 2;
  let refreshes: "fine" | "unreachable" | "signed out" = "fine";
  const session = {
    token: () => token,
    refresh: vi.fn(() => {
      if (refreshes === "signed out") token = null;
      if (refreshes === "fine") token = `token-${next++}`;
      return Promise.resolve(refreshes === "fine");
    }),
  };
  const frames: Frame[] = [];
  const statuses: LiveStatus[] = [];
  const subscribed: boolean[] = [];
  const feed = new LiveFeed({
    url: "ws://localhost/api/ws/live",
    session,
    channels,
    open,
    onFrame: (frame) => frames.push(frame),
    onStatus: (status) => statuses.push(status),
    onSubscribed: (again) => subscribed.push(again),
  });
  const socket = (i = -1): FakeSocket => {
    const found = sockets.at(i);
    if (found === undefined) throw new Error(`no socket ${i}`);
    return found;
  };
  return {
    feed,
    sockets,
    socket,
    session,
    frames,
    statuses,
    subscribed,
    setToken: (value: string | null) => (token = value),
    refreshesAre: (how: typeof refreshes) => (refreshes = how),
  };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-23T00:00:00Z"));
});

afterEach(() => {
  vi.useRealTimers();
});

describe("the live feed", () => {
  it("signs in with its first message, then subscribes, and is live once subscribed", () => {
    const t = setUp();
    t.feed.start();
    expect(t.statuses).toEqual(["connecting"]);
    expect(t.socket().sent).toEqual([]);

    t.socket().open();
    expect(t.socket().sent).toEqual([{ type: "auth", token: "token-1" }]);

    t.socket().say({ type: "ready", expires_at: "2026-12-23T00:15:00Z" });
    expect(t.socket().sent.at(-1)).toEqual({ type: "subscribe", channels: LOGS });
    expect(t.subscribed).toEqual([]);

    t.socket().say({ type: "subscribed", channels: LOGS });
    expect(t.statuses).toEqual(["connecting", "live"]);
    expect(t.subscribed).toEqual([false]);
  });

  it("passes on the feed's frames, and nothing else", () => {
    const t = setUp();
    t.feed.start();
    t.socket().live();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);

    t.socket().say({ type: "log", data: { event_id: "a" } });
    t.socket().say({ type: "missed", count: 3 });
    t.socket().say({ type: "anomaly", data: { anomaly_id: "b" } });
    t.socket().say({ type: "error", message: "channels.logs: extra inputs" });
    t.socket().say({ type: "something new" });
    t.socket().say("not JSON");
    t.socket().say("[1, 2]");

    expect(t.frames.map((f) => f.type)).toEqual(["log", "missed", "anomaly"]);
    expect(warn).toHaveBeenCalledOnce();
    warn.mockRestore();
  });

  it("sends other channels at once when signed in, else once it is", () => {
    const t = setUp();
    t.feed.start();
    t.socket().open();
    const errors: Channels = { logs: { severity: ["error"] } };
    t.feed.setChannels(errors);
    expect(t.socket().sent).toEqual([{ type: "auth", token: "token-1" }]);

    t.socket().say({ type: "ready", expires_at: "2026-12-23T00:15:00Z" });
    expect(t.socket().sent.at(-1)).toEqual({ type: "subscribe", channels: errors });
    t.socket().say({ type: "subscribed", channels: errors });

    t.feed.setChannels(LOGS);
    expect(t.socket().sent.at(-1)).toEqual({ type: "subscribe", channels: LOGS });
    t.socket().say({ type: "subscribed", channels: LOGS });
    expect(t.subscribed).toEqual([false, false]); // a change of channels misses nothing
  });

  it("sends a newer token a minute before the one it sent expires", async () => {
    const t = setUp();
    t.feed.start();
    t.socket().live(15);

    await vi.advanceTimersByTimeAsync(14 * MINUTE - 1);
    expect(t.session.refresh).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(1);
    expect(t.session.refresh).toHaveBeenCalledOnce();
    expect(t.socket().sent.at(-1)).toEqual({ type: "auth", token: "token-2" });
  });

  it("sends the page's newer token without refreshing it again", async () => {
    const t = setUp();
    t.feed.start();
    t.socket().live(15);
    t.setToken("token-from-a-request");

    await vi.advanceTimersByTimeAsync(14 * MINUTE);
    expect(t.session.refresh).not.toHaveBeenCalled();
    expect(t.socket().sent.at(-1)).toEqual({ type: "auth", token: "token-from-a-request" });
  });

  it("tries to renew again while the API cannot be reached, as long as the token holds", async () => {
    const t = setUp();
    t.feed.start();
    t.socket().live(15);
    t.refreshesAre("unreachable");

    await vi.advanceTimersByTimeAsync(14 * MINUTE); // tries at 60, 50, 40, 30, 20, 10 s left
    await vi.advanceTimersByTimeAsync(MINUTE);
    expect(t.session.refresh).toHaveBeenCalledTimes(6);
    expect(t.socket().sent.filter((m) => m["type"] === "auth")).toHaveLength(1);
  });

  it("connects again after 1, 2, 5, then every 10 seconds, and says what may be missing", async () => {
    const t = setUp();
    t.feed.start();
    t.socket().live();
    t.socket().end(1006);
    expect(t.statuses.at(-1)).toBe("reconnecting");

    for (const wait of [1_000, 2_000, 5_000, 10_000, 10_000]) {
      const before = t.sockets.length;
      await vi.advanceTimersByTimeAsync(wait - 1);
      expect(t.sockets).toHaveLength(before);
      await vi.advanceTimersByTimeAsync(1);
      expect(t.sockets).toHaveLength(before + 1);
      t.socket().end(1006); // the API is still away
    }

    await vi.advanceTimersByTimeAsync(10_000);
    t.socket().live();
    expect(t.socket().sent[0]).toEqual({ type: "auth", token: "token-1" });
    expect(t.statuses.at(-1)).toBe("live");
    expect(t.subscribed).toEqual([false, true]);

    t.socket().end(1006); // live again: the waits start over
    const before = t.sockets.length;
    await vi.advanceTimersByTimeAsync(1_000);
    expect(t.sockets).toHaveLength(before + 1);
  });

  it("does not say lines are missing when it was never live", async () => {
    const t = setUp();
    t.feed.start();
    t.socket().end(1006); // the API was not there yet
    expect(t.statuses).toEqual(["connecting"]);

    await vi.advanceTimersByTimeAsync(1_000);
    t.socket().live();
    expect(t.subscribed).toEqual([false]);
  });

  it("refreshes the token after a 4401, then connects with the new one", async () => {
    const t = setUp();
    t.feed.start();
    t.socket().live();

    t.socket().end(4401);
    await vi.advanceTimersByTimeAsync(0);
    expect(t.session.refresh).toHaveBeenCalledOnce();

    await vi.advanceTimersByTimeAsync(1_000);
    t.socket().open();
    expect(t.socket().sent[0]).toEqual({ type: "auth", token: "token-2" });
  });

  it("stops for good once the page is signed out", async () => {
    const t = setUp();
    t.feed.start();
    t.socket().live();
    t.refreshesAre("signed out");

    t.socket().end(4401);
    await vi.advanceTimersByTimeAsync(MINUTE);
    expect(t.statuses.at(-1)).toBe("signed-out");
    expect(t.sockets).toHaveLength(1);
  });

  it("does not sign in without a token", () => {
    const t = setUp();
    t.setToken(null);
    t.feed.start();
    t.socket().open();
    expect(t.socket().sent).toEqual([]);
    expect(t.statuses.at(-1)).toBe("signed-out");
  });

  it("closes on stop() and never connects again", async () => {
    const t = setUp();
    t.feed.start();
    t.socket().live();

    t.feed.stop();
    expect(t.socket().closedWith).toBe(1000);
    t.socket().end(1000); // what the browser says next is not heard
    t.socket().say({ type: "log", data: {} });
    await vi.advanceTimersByTimeAsync(20 * MINUTE);
    expect(t.sockets).toHaveLength(1);
    expect(t.frames).toEqual([]);
    expect(t.session.refresh).not.toHaveBeenCalled();
  });

  it("is on the page's own website, encrypted when the page is", () => {
    expect(liveUrl({ protocol: "http:", host: "localhost:5173" })).toBe(
      "ws://localhost:5173/api/ws/live",
    );
    expect(liveUrl({ protocol: "https:", host: "logs.example.org" })).toBe(
      "wss://logs.example.org/api/ws/live",
    );
  });
});
