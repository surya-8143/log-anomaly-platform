import { describe, expect, it, vi } from "vitest";
import { T0, at } from "@/test/data";
import { Player } from "./player";

function playing() {
  let ticks = 1_000; // a computer's own count starts anywhere
  const player = new Player({ start: at(0), end: at(10) }, () => ticks);
  return { player, wait: (ms: number) => (ticks += ms) };
}

describe("the recording's clock", () => {
  it("starts at the recording's start and runs as a real one", () => {
    const { player, wait } = playing();
    expect(player.now()).toBe(T0);
    wait(1_500.7);
    expect(player.now()).toBe(T0 + 1_500);
  });

  it("goes on from where it jumps to", () => {
    const { player, wait } = playing();
    wait(30_000);
    player.jump(T0 + 120_000);
    wait(1_000);
    expect(player.now()).toBe(T0 + 121_000);
  });

  it("stands still at the end, and starts again from there", () => {
    const { player, wait } = playing();
    wait(3_600_000);
    expect(player.now()).toBe(player.end);
    player.jump(player.start);
    wait(5);
    expect(player.now()).toBe(T0 + 5);
  });

  it("does not leave the recording", () => {
    const { player } = playing();
    player.jump(0);
    expect(player.now()).toBe(player.start);
    player.jump(Date.parse("2030-01-01T00:00:00Z"));
    expect(player.now()).toBe(player.end);
  });

  it("tells of each jump, until told to stop", () => {
    const { player } = playing();
    const heard = vi.fn();
    const stop = player.subscribe(heard);
    player.jump(T0 + 1);
    expect(heard).toHaveBeenCalledTimes(1);
    stop();
    player.jump(T0 + 2);
    expect(heard).toHaveBeenCalledTimes(1);
  });
});
