import { act, render, screen } from "@testing-library/react";
import { userEvent } from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { T0 } from "@/test/data";
import { FOUND, recording } from "@/test/recording";
import { Bar } from "./bar";
import { Player } from "./player";
import { storyOf } from "./story";

function drawn(made = recording()) {
  const player = new Player(made, () => 0);
  const open = vi.fn();
  const again = vi.fn();
  render(<Bar player={player} story={storyOf(made)} open={open} again={again} />);
  return { player, open, again, user: userEvent.setup() };
}
const buttons = () => screen.getAllByRole("button").map((button) => button.textContent);

describe("the bar under the page", () => {
  it("says that it is a recording, of when, and where it is from", () => {
    drawn();
    const bar = screen.getByRole("complementary", { name: "The recording" });
    expect(bar).toHaveTextContent("Recording of December 22, 2026, 09:30:00");
    expect(screen.getByRole("link", { name: "About" })).toHaveAttribute(
      "href",
      "https://github.com/surya-8143/log-anomaly-platform",
    );
  });

  it("goes through the story, a button at a time", async () => {
    const { player, open, again, user } = drawn();
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("runs as usual");

    await user.click(screen.getByRole("button", { name: "Skip to the outage" }));
    expect(player.now()).toBe(T0 + 117_000);
    act(() => player.jump(T0 + 121_000));
    expect(status).toHaveTextContent("went down at 09:32:00");

    await user.click(screen.getByRole("button", { name: "Skip to the alarm" }));
    expect(status).toHaveTextContent("opened an incident by itself");
    await user.click(screen.getByRole("button", { name: "See the incident" }));
    expect(open).toHaveBeenCalledWith(`/incidents/${FOUND.incident_id}`);

    await user.click(screen.getByRole("button", { name: "Skip to its end" }));
    expect(status).toHaveTextContent("closed the incident");
    expect(buttons()).toEqual(["See the incident", "Play it again"]);
    act(() => player.jump(player.end));
    expect(status).toHaveTextContent("The recording ends here.");
    await user.click(screen.getByRole("button", { name: "Play it again" }));
    expect(again).toHaveBeenCalledOnce();
  });

  it("follows the clock by itself", () => {
    vi.useFakeTimers();
    try {
      let ticks = 0;
      const made = recording();
      const player = new Player(made, () => ticks);
      render(<Bar player={player} story={null} open={() => {}} again={() => {}} />);
      ticks = 5_000;
      act(() => vi.advanceTimersByTime(250));
      expect(screen.getByText("09:30:05")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("only plays when there is no story to tell", () => {
    drawn(recording({ fault: 7 }));
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    expect(buttons()).toEqual(["Play it again"]);
  });
});
