import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LiveFeed, type Channels, type Frame } from "@/live/socket";
import { T0 } from "@/test/data";
import { recording } from "@/test/recording";
import { Player } from "./player";
import { ReplaySocket } from "./socket";

/** The dashboard's own live feed (ADR 0065) on the recording's socket. */
function listening(channels: Channels) {
  const made = recording();
  const player = new Player(made, () => Date.now());
  const frames: Frame[] = [];
  const statuses: string[] = [];
  const subscribed: boolean[] = [];
  const feed = new LiveFeed({
    url: "wss://nowhere/api/ws/live",
    session: { token: () => "recording", refresh: () => Promise.resolve(true) },
    channels,
    onFrame: (frame) => frames.push(frame),
    onStatus: (status) => statuses.push(status),
    onSubscribed: (again) => subscribed.push(again),
    open: (_url, handlers) => {
      const socket = new ReplaySocket(made, player);
      socket.onopen = () => handlers.opened();
      socket.onmessage = (event) => handlers.received(String(event.data));
      return socket;
    },
  });
  feed.start();
  const services = () =>
    frames.map((frame) => (frame.type === "log" ? frame.data.service : frame.type));
  return { feed, player, frames, statuses, subscribed, services };
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("the recording's live feed", () => {
  it("signs the page in and sends each line when its moment is played", async () => {
    const { frames, statuses, subscribed } = listening({ logs: {} });
    await vi.advanceTimersByTimeAsync(50);
    expect(statuses).toEqual(["connecting", "live"]);
    expect(subscribed).toEqual([false]);
    expect(frames).toEqual([]); // what came before is asked for, not sent
    await vi.advanceTimersByTimeAsync(5_000);
    expect(frames).toHaveLength(5);
    expect(frames[0]).toMatchObject({ type: "log", data: { template: "request <*> completed" } });
  });

  it("sends what was skipped after a jump, each line once", async () => {
    const { player, frames } = listening({ logs: {} });
    await vi.advanceTimersByTimeAsync(1_050);
    const before = frames.length;
    player.jump(T0 + 61_000);
    await vi.advanceTimersByTimeAsync(150);
    expect(frames.length - before).toBe(60);
    const ids = frames.map((frame) => (frame.type === "log" ? frame.data.event_id : ""));
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("sends only what is subscribed to, also after a change", async () => {
    const { feed, player, frames, services } = listening({ logs: { service: ["shop-orders"] } });
    await vi.advanceTimersByTimeAsync(20_050);
    expect(services()).toEqual(["shop-orders", "shop-orders"]);
    frames.length = 0;
    feed.setChannels({ logs: { severity: ["error"], service: null } });
    player.jump(T0 + 200_000);
    await vi.advanceTimersByTimeAsync(150);
    expect(frames).toHaveLength(6); // the outage's
    frames.length = 0;
    feed.setChannels({ logs: { trace_id: "trace-240" } });
    player.jump(T0 + 300_000);
    await vi.advanceTimersByTimeAsync(150);
    expect(frames).toHaveLength(1);
  });

  it("sends no lines to a page that did not ask for them", async () => {
    const { frames, statuses } = listening({ incidents: {} });
    await vi.advanceTimersByTimeAsync(5_000);
    expect(statuses).toContain("live");
    expect(frames).toEqual([]);
  });

  it("is silent once closed, and at the recording's end", async () => {
    const { feed, player, frames } = listening({ logs: {} });
    await vi.advanceTimersByTimeAsync(2_050);
    feed.setChannels({ logs: { service: null } }); // it still has one timer, not two
    player.jump(player.end);
    await vi.advanceTimersByTimeAsync(150);
    const all = frames.length;
    await vi.advanceTimersByTimeAsync(60_000);
    expect(frames).toHaveLength(all);
    feed.stop();
    player.jump(player.start);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(frames).toHaveLength(all);
    expect(vi.getTimerCount()).toBe(0);
  });
});
