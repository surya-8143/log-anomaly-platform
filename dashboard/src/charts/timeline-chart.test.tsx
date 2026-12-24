import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { T0 } from "@/test/data";
import { renderWith } from "@/test/render";
import { drawnAt } from "@/test/width";
import { spanOf, type Lane, type TimelineItem } from "./timeline";
import { TimelineChart, TimelineTable } from "./timeline-chart";

const WIDTH = 360;
drawnAt(WIDTH);

function item(
  title: string,
  seconds: number,
  shape: TimelineItem["shape"],
  lasting = 0,
  lines: string[] = [],
): TimelineItem {
  const start = T0 + seconds * 1_000;
  return { id: title, start, end: start + lasting * 1_000, shape, color: "red", title, lines };
}

const LANES: Lane[] = [
  {
    id: "faults",
    name: "Chaos fault",
    items: [
      item("the fault", 0, "bar", 60, ["On orders-db"]),
      item("after it", 60, "margin", 120, ["Still counts"]),
    ],
  },
  {
    id: "orders",
    name: "orders",
    items: [item("a minute", 30, "bar", 60), item("a request", 45, "dot", 0, ["Trace 4bf92f35"])],
  },
  {
    id: "incident",
    name: "Incident",
    items: [item("open", 50, "line", 300), item("opened", 50, "diamond")],
  },
];

function timeline(lanes = LANES) {
  const domain = spanOf(lanes) ?? ([T0, T0 + 60_000] as const);
  const view = renderWith(<TimelineChart label="The timeline" lanes={lanes} domain={domain} />);
  const group = screen.getByRole("group", { name: /^The timeline\. Arrow keys move/ });
  return { ...view, group, drawing: group.querySelector<HTMLElement>("svg")! };
}

/** What the tooltip is about, or null when there is none. */
function shown(): string | null {
  return screen.queryByRole("status")?.querySelector("p")?.textContent ?? null;
}

describe("a timeline", () => {
  it("names its lanes, and writes its times to the second when they are close", () => {
    const { drawing } = timeline([
      { id: "a", name: "orders", items: [item("one", 0, "dot"), item("two", 20, "dot")] },
    ]);
    expect(within(drawing).getByText("orders")).toBeInTheDocument();
    expect(within(drawing).getAllByText(/^09:30:\d\d$/).length).toBeGreaterThan(0);
  });

  it("draws spans under moments: bars, a hatched margin, a thin line, a dot and a diamond", () => {
    const { drawing } = timeline();
    expect(drawing.querySelector("rect[fill^='url(#hatch-']")).toBeInTheDocument();
    expect(drawing.querySelector("rect[height='4']")).toBeInTheDocument();
    const marks = [...drawing.querySelectorAll("circle[r='4'], rect[transform], rect[rx]")];
    const moments = marks.map((el) => el.tagName === "circle" || el.hasAttribute("transform"));
    expect(moments).toEqual([false, false, false, false, true, true]);
  });

  it("goes through what happened in time order with the arrow keys, Home and End", async () => {
    const { group, user } = timeline();
    expect(shown()).toBeNull();
    await user.tab();
    expect(group).toHaveFocus();
    expect(shown()).toBe("the fault");
    expect(screen.getByRole("listitem")).toHaveTextContent("On orders-db");
    await user.keyboard("{ArrowLeft}"); // nowhere before the first
    expect(shown()).toBe("the fault");

    const seen = [];
    for (let i = 0; i < 6; i += 1) {
      await user.keyboard("{ArrowRight}");
      seen.push(shown());
    }
    expect(seen).toEqual(["a minute", "a request", "open", "opened", "after it", "after it"]);
    await user.keyboard("{Home}");
    expect(shown()).toBe("the fault");
    await user.keyboard("{End}a"); // any other key is left alone
    expect(shown()).toBe("after it");

    await user.keyboard("{Escape}");
    expect(shown()).toBeNull();
    await user.keyboard("{ArrowRight}");
    expect(shown()).toBe("a minute");
    await user.tab();
    expect(shown()).toBeNull();
  });

  it("tells what is under the pointer, a moment before the span it lies on", () => {
    const { group, drawing } = timeline();
    // One hit target each, in the drawing's order: later ones lie over earlier ones.
    const targets = [...drawing.querySelectorAll("rect[fill='transparent']")];
    const told = targets.map((target) => {
      fireEvent.pointerEnter(target);
      return shown();
    });
    expect(told).toEqual(["the fault", "a minute", "open", "after it", "a request", "opened"]);
    for (const target of targets)
      expect(Number(target.getAttribute("width"))).toBeGreaterThanOrEqual(12);
    fireEvent.pointerLeave(group);
    expect(shown()).toBeNull();
  });

  it("keeps its tooltip inside the chart", async () => {
    const { user } = timeline();
    await user.tab();
    for (let i = 0; i < 6; i += 1) {
      const { left, width } = screen.getByRole("status").style;
      expect(parseFloat(left)).toBeGreaterThanOrEqual(0);
      expect(parseFloat(left) + parseFloat(width)).toBeLessThanOrEqual(WIDTH);
      await user.keyboard("{ArrowRight}");
    }
  });

  it("has nothing to go through when nothing happened", async () => {
    const { user } = timeline([{ id: "a", name: "orders", items: [] }]);
    await user.tab();
    await user.keyboard("{ArrowRight}{End}");
    expect(shown()).toBeNull();
  });
});

describe("a timeline's table", () => {
  it("has every item in time order; a moment has no end", () => {
    renderWith(<TimelineTable caption="The timeline" lanes={LANES} />);
    const table = screen.getByRole("table", { name: "The timeline" });
    const rows = within(table).getAllByRole("row").slice(1);
    const cells = rows.map((row) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    );
    expect(cells).toEqual([
      ["09:30:00.000", "09:31:00.000", "Chaos fault", "the fault. On orders-db"],
      ["09:30:30.000", "09:31:30.000", "orders", "a minute"],
      ["09:30:45.000", "", "orders", "a request. Trace 4bf92f35"],
      ["09:30:50.000", "09:35:50.000", "Incident", "open"],
      ["09:30:50.000", "", "Incident", "opened"],
      ["09:31:00.000", "09:33:00.000", "Chaos fault", "after it. Still counts"],
    ]);
  });
});
