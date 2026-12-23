import { describe, expect, it } from "vitest";
import {
  MOST_PAGES,
  everyTemplate,
  learned,
  learnedDomain,
  paramsOf,
  pieces,
  rangeMs,
  seenSince,
  shareOf,
  shown,
  totalLines,
  viewOf,
  widened,
  type Template,
  type TemplateView,
} from "./templates-data";

const T0 = Date.parse("2026-12-22T10:00:00Z");

/** An ISO time `minutes` after 10:00 UTC. */
function at(minutes: number): string {
  return new Date(T0 + minutes * 60_000).toISOString();
}

function template(id: number, fields: Partial<Template> = {}): Template {
  return {
    template_id: id,
    template: `template ${id}`,
    first_seen: at(id),
    updated_at: at(id),
    lines: 10,
    ...fields,
  };
}

const VIEW: TemplateView = { range: "24h", sort: "lines", find: "" };

describe("the address", () => {
  it("gives the view, and the defaults for what it does not say", () => {
    expect(viewOf(new URLSearchParams("span=7d&sort=newest&find=pay"))).toEqual({
      range: "7d",
      sort: "newest",
      find: "pay",
    });
    expect(viewOf(new URLSearchParams("span=1y&sort=worst"))).toEqual(VIEW);
  });

  it("leaves the defaults out", () => {
    expect(paramsOf(VIEW).toString()).toBe("");
    const view: TemplateView = { range: "1h", sort: "learned", find: "order placed" };
    expect(viewOf(paramsOf(view))).toEqual(view);
  });

  it("knows each span's length", () => {
    expect([rangeMs("1h"), rangeMs("24h"), rangeMs("7d")]).toEqual([
      3_600_000, 86_400_000, 604_800_000,
    ]);
  });
});

describe("reading every page", () => {
  it("follows each page's next, and keeps the first page's span", async () => {
    const asked: (string | null)[] = [];
    const catalog = await everyTemplate((cursor) => {
      asked.push(cursor);
      const n = asked.length;
      return Promise.resolve({
        since: at(-n),
        until: at(n),
        items: [template(n)],
        next: n < 3 ? `after-${n}` : null,
      });
    });
    expect(asked).toEqual([null, "after-1", "after-2"]);
    expect(catalog).toEqual({
      since: at(-1),
      until: at(1),
      items: [template(1), template(2), template(3)],
      complete: true,
    });
  });

  it("stops after MOST_PAGES pages, and says so", async () => {
    let pages = 0;
    const catalog = await everyTemplate(() => {
      pages += 1;
      return Promise.resolve({
        since: at(0),
        until: at(1),
        items: [template(pages)],
        next: "more",
      });
    });
    expect(pages).toBe(MOST_PAGES);
    expect(catalog.items).toHaveLength(MOST_PAGES);
    expect(catalog.complete).toBe(false);
  });
});

describe("the list", () => {
  // Not in ID order, so that a sort without its tie-break would keep 3 before 1.
  const all = [
    template(3, { template: "payment taken", lines: 5, first_seen: at(20) }),
    template(1, { template: "Order placed", lines: 5, first_seen: at(30) }),
    template(2, { template: "Payment refused <*>", lines: 50, first_seen: at(10) }),
    template(12, { template: "Stock low", lines: 0, first_seen: at(20) }),
  ];
  const ids = (view: Partial<TemplateView>) =>
    shown(all, { ...VIEW, ...view }).map((t) => t.template_id);

  it("finds by the words, whatever their case, or by the ID", () => {
    expect(ids({ find: "PAYMENT" })).toEqual([2, 3]);
    expect(ids({ find: "  taken " })).toEqual([3]);
    expect(ids({ find: "12" })).toEqual([12]);
    expect(ids({ find: "1" })).toEqual([1]); // not 12: the ID whole
    expect(ids({ find: "nothing" })).toEqual([]);
  });

  it("sorts by lines, newest or the order learned, ties by ID", () => {
    expect(ids({ sort: "lines" })).toEqual([2, 1, 3, 12]);
    expect(ids({ sort: "newest" })).toEqual([1, 12, 3, 2]);
    expect(ids({ sort: "learned" })).toEqual([1, 2, 3, 12]);
  });

  it("does not reorder the catalog it was given", () => {
    shown(all, { ...VIEW, sort: "newest" });
    expect(all.map((t) => t.template_id)).toEqual([3, 1, 2, 12]);
  });

  it("adds up the lines", () => {
    expect(totalLines(all)).toBe(60);
  });

  it("writes a share, never 0 % for a template that wrote lines", () => {
    expect([shareOf(5_899, 8_436), shareOf(9, 8_436), shareOf(2, 8_436)]).toEqual([
      "69.9%",
      "0.1%",
      "<0.1%",
    ]);
    expect([shareOf(0, 8_436), shareOf(0, 0)]).toEqual(["0%", "–"]);
  });
});

describe("a template's text", () => {
  it("comes in pieces, the <*> apart", () => {
    expect(pieces("charged <*> for <*>")).toEqual([
      { text: "charged ", wild: false },
      { text: "<*>", wild: true },
      { text: " for ", wild: false },
      { text: "<*>", wild: true },
    ]);
    expect(pieces("<*>")).toEqual([{ text: "<*>", wild: true }]);
    expect(pieces("order placed")).toEqual([{ text: "order placed", wild: false }]);
  });

  it("was widened when it changed after it was first seen", () => {
    expect(widened(template(1))).toBe(false);
    expect(widened(template(1, { updated_at: at(5) }))).toBe(true);
  });
});

describe("first seen", () => {
  const all = [
    template(3, { first_seen: at(30) }),
    template(1),
    template(2, { first_seen: at(0) }),
  ];

  it("counts the templates known, one more at each first sighting, held to the end", () => {
    expect(learned(all, at(60))).toEqual([
      { t: Date.parse(at(0)), v: 1 },
      { t: Date.parse(at(1)), v: 2 },
      { t: Date.parse(at(30)), v: 3 },
      { t: Date.parse(at(60)), v: 3 },
    ]);
    expect(learned(all, at(30))).toHaveLength(3); // the last sighting is the end
    expect(learned([], at(60))).toEqual([]);
  });

  it("starts the line's span a little before the first template", () => {
    // 2 % of the 100 minutes before the end, so the first step is not on the axis.
    expect(learnedDomain(all, at(100))).toEqual([T0 - 2 * 60_000, Date.parse(at(100))]);
    // At least a minute.
    expect(learnedDomain(all, at(10))[0]).toBe(T0 - 60_000);
  });

  it("finds the templates first seen at or after a time, the oldest first", () => {
    expect(seenSince(all, Date.parse(at(1))).map((t) => t.template_id)).toEqual([1, 3]);
    expect(seenSince(all, Date.parse(at(31)))).toEqual([]);
  });
});
