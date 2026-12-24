import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { at, T0 } from "@/test/data";
import { renderWith } from "@/test/render";
import { drawnAt } from "@/test/width";
import type { Point } from "./geometry";
import { TimeChart, type Series, type TimeChartProps } from "./time-chart";

const WIDTH = 320; // a phone's
drawnAt(WIDTH);

const MINUTE = 60_000;

/** A value a minute from 09:30 on the tests' clock; null where none was counted. */
function points(...values: (number | null)[]): Point[] {
  return values.map((v, i) => ({ t: T0 + i * MINUTE, v }));
}

function series(name: string, values: (number | null)[], fields: Partial<Series> = {}): Series {
  return { id: name, name, color: "red", points: points(...values), ...fields };
}

function chart(fields: Partial<TimeChartProps> = {}) {
  const given: TimeChartProps = {
    label: "Scores",
    series: [series("storefront", [1, 2, 3])],
    domain: [T0, Date.parse(at(2))],
    stepMs: MINUTE,
    ...fields,
  };
  const view = renderWith(<TimeChart {...given} />);
  const group = screen.getByRole("group", { name: /^Scores\. Arrow keys move/ });
  // What is drawn is one picture to a screen reader (aria-hidden), so it has no roles.
  const drawing = group.querySelector<HTMLElement>("svg")!;
  return { ...view, group, drawing, written: () => within(drawing).queryAllByText(/./) };
}

/** The tooltip's words: the crosshair's time, then a line for each series. */
function tooltip(): (string | null)[] {
  const box = screen.getByRole("status");
  return [
    box.querySelector("p")!.textContent,
    ...within(box)
      .getAllByRole("listitem")
      .map((li) => li.textContent),
  ];
}

describe("a time chart", () => {
  it("draws a line for each series, and names each at its end where the ends sit apart", () => {
    const { drawing } = chart({
      series: [series("storefront", [1, 2, 9]), series("orders", [1, 1, 1])],
    });
    expect(drawing.querySelectorAll("path")).toHaveLength(2);
    expect(within(drawing).getByText("storefront 9")).toBeInTheDocument();
    expect(within(drawing).getByText("orders 1")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "storefront",
      "orders",
    ]);
  });

  it("leaves the names to the legend when two lines end together", () => {
    const { drawing } = chart({
      series: [series("storefront", [1, 5, 5]), series("orders", [2, 1, 5])],
    });
    expect(within(drawing).queryByText(/storefront|orders/)).not.toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  it("writes one series' last value with no name, and needs no legend", () => {
    const { drawing } = chart({ series: [series("known", [1, 2, 7])] });
    expect(within(drawing).getByText("7")).toBeInTheDocument();
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });

  it("runs the reference across the whole plot, dashed, named with its value", () => {
    const { drawing } = chart({
      reference: { name: "Threshold", points: [{ t: T0 + MINUTE, v: 8 }] },
    });
    expect(within(drawing).getByText("Threshold 8")).toBeInTheDocument();
    const dashed = drawing.querySelector("path[stroke-dasharray]")!;
    // One value, a minute in: held from the plot's left edge to its right (320 - 48 - 112).
    expect(dashed.getAttribute("d")).toMatch(/^M0,.*L160,[\d.]+$/);
  });

  it("draws no reference whose values are all missing", () => {
    const { drawing } = chart({ reference: { name: "Threshold", points: points(null, null) } });
    expect(drawing.querySelector("path[stroke-dasharray][d^=M]")).toBeNull();
    expect(within(drawing).queryByText(/Threshold/)).not.toBeInTheDocument();
  });

  it("marks a value with none beside it, which has no line to show it", () => {
    const { drawing } = chart({ series: [series("storefront", [4, null, null, 1, 2])] });
    expect(drawing.querySelectorAll("circle[r='3']")).toHaveLength(1);
  });

  it("marks each power of ten on a log scale, zero kept, and on a scale of shares", () => {
    const log = chart({ scale: "log", series: [series("storefront", [0, 20, 900])] });
    const ticks = log.written().map((el) => el.textContent);
    expect(ticks).toEqual(expect.arrayContaining(["0", "1", "10", "100", "1,000"]));
    log.unmount();

    const ratio = chart({
      scale: "ratio",
      format: (v) => `${v}×`,
      series: [series("storefront", [0.03, 1, 20])],
    });
    expect(ratio.written().map((el) => el.textContent)).toEqual(
      expect.arrayContaining(["0.01×", "0.1×", "1×", "10×", "100×"]),
    );
  });

  it("moves its crosshair with the arrow keys, Home and End, and Escape puts it away", async () => {
    const { group, user } = chart({
      series: [series("storefront", [1, 2, 3]), series("orders", [4, null, 6])],
      reference: { name: "Threshold", points: points(8, 8, 9) },
    });
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    await user.tab();
    expect(group).toHaveFocus();
    expect(tooltip()).toEqual(["Dec 22, 09:32", "3storefront", "6orders", "9Threshold"]);

    await user.keyboard("{ArrowRight}"); // nowhere past the newest
    expect(tooltip()[0]).toBe("Dec 22, 09:32");
    await user.keyboard("{ArrowLeft}");
    expect(tooltip()).toEqual(["Dec 22, 09:31", "2storefront", "no dataorders", "8Threshold"]);
    await user.keyboard("{Home}{ArrowLeft}"); // nor before the oldest
    expect(tooltip()[0]).toBe("Dec 22, 09:30");
    await user.keyboard("{End}");
    expect(tooltip()[0]).toBe("Dec 22, 09:32");
    await user.keyboard("a"); // any other key is left alone
    expect(tooltip()[0]).toBe("Dec 22, 09:32");

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    await user.keyboard("{ArrowLeft}"); // back from the newest
    expect(tooltip()[0]).toBe("Dec 22, 09:31");
    await user.tab();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("snaps its crosshair to the time nearest the pointer, until the pointer leaves", () => {
    const { drawing } = chart(); // its plot: 160 px for two minutes
    const plot = drawing.querySelector("rect")!;
    fireEvent.pointerMove(plot, { clientX: 70 });
    expect(tooltip()).toEqual(["Dec 22, 09:31", "2storefront"]);
    fireEvent.pointerMove(plot, { clientX: 150 });
    expect(tooltip()[0]).toBe("Dec 22, 09:32");
    fireEvent.pointerLeave(plot);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("keeps its tooltip inside the chart at every time, on a phone too", async () => {
    const { user } = chart({
      series: [series("storefront", [1, 2, 3, 4, 5, 6, 7])],
      domain: [T0, Date.parse(at(6))],
    });
    await user.tab();
    await user.keyboard("{Home}");
    for (let i = 0; i < 7; i += 1) {
      const { left, width } = screen.getByRole("status").style;
      expect(parseFloat(left)).toBeGreaterThanOrEqual(0);
      expect(parseFloat(left) + parseFloat(width)).toBeLessThanOrEqual(WIDTH);
      await user.keyboard("{ArrowRight}");
    }
  });

  it("has nothing to point at when it has no value", async () => {
    const { user, drawing } = chart({ series: [series("storefront", [])] });
    await user.tab();
    await user.keyboard("{Home}{End}");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(drawing.querySelectorAll("circle")).toHaveLength(0);
  });
});
