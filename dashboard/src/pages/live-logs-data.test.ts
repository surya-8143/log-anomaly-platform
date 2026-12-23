import { describe, expect, it } from "vitest";
import {
  EMPTY,
  EVERYTHING,
  HISTORY,
  channelsOf,
  filterOf,
  instant,
  isMoveKey,
  merge,
  moveTo,
  newest,
  paramsOf,
  queryOf,
  reduce,
  shows,
  type Line,
  type Stream,
} from "./live-logs-data";

function line(event_id: string, time: string, more: Partial<Line> = {}): Line {
  return {
    event_id,
    time,
    service: "shop-orders",
    severity: "info",
    template_id: 1,
    message: `line ${event_id}`,
    attributes: {},
    trace_id: null,
    span_id: null,
    ...more,
  };
}

const ids = (stream: Stream) => stream.lines.map((entry) => entry.line.event_id);

describe("a line's time", () => {
  it("sorts to the microsecond, with or without a fraction", () => {
    const times = [
      "2026-12-22T22:41:00.5Z",
      "2026-12-22T22:41:00Z",
      "2026-12-22T22:41:00.000002Z",
      "2026-12-22T22:41:00.000001Z",
      "2026-12-22T22:40:59.999999+00:00",
    ];
    const sorted = [...times].sort((a, b) => instant(a) - instant(b));
    expect(sorted).toEqual([
      "2026-12-22T22:40:59.999999+00:00",
      "2026-12-22T22:41:00Z",
      "2026-12-22T22:41:00.000001Z",
      "2026-12-22T22:41:00.000002Z",
      "2026-12-22T22:41:00.5Z",
    ]);
    expect(instant("2026-12-22T22:41:00.123456Z") - instant("2026-12-22T22:41:00Z")).toBe(123_456);
  });
});

describe("merge", () => {
  it("puts each line in its place, in time order and then by ID", () => {
    const into = merge([], [line("b", "2026-12-22T22:41:02Z"), line("a", "2026-12-22T22:41:00Z")]);
    const out = merge(into, [line("d", "2026-12-22T22:41:01Z"), line("c", "2026-12-22T22:41:01Z")]);
    expect(out.map((e) => e.line.event_id)).toEqual(["a", "c", "d", "b"]);
  });

  it("keeps a line once, though the history and the feed both send it", () => {
    const history = [line("a", "2026-12-22T22:41:00Z"), line("b", "2026-12-22T22:41:01.5Z")];
    const fed = [line("b", "2026-12-22T22:41:01.500000Z"), line("b", "2026-12-22T22:41:01.5Z")];
    expect(merge(merge([], history), fed).map((e) => e.line.event_id)).toEqual(["a", "b"]);
  });

  it("keeps only the newest lines", () => {
    const lines = ["1", "2", "3", "4"].map((s) => line(s, `2026-12-22T22:41:0${s}Z`));
    expect(merge([], lines, 3).map((e) => e.line.event_id)).toEqual(["2", "3", "4"]);
  });
});

describe("the filter", () => {
  const error = line("e", "2026-12-22T22:41:00Z", {
    service: "shop-payments",
    severity: "error",
    message: "Payment DECLINED by the bank",
  });

  it("lets through the service, the levels and the text asked for", () => {
    expect(shows(error, EVERYTHING)).toBe(true);
    expect(shows(error, { ...EVERYTHING, service: "shop-payments" })).toBe(true);
    expect(shows(error, { ...EVERYTHING, service: "shop-orders" })).toBe(false);
    expect(shows(error, { ...EVERYTHING, levels: ["warn", "error"] })).toBe(true);
    expect(shows(error, { ...EVERYTHING, levels: ["warn"] })).toBe(false);
    expect(shows(error, { ...EVERYTHING, find: " declined " })).toBe(true);
    expect(shows(error, { ...EVERYTHING, find: "accepted" })).toBe(false);
  });

  it("lets a line with no level through only when no level is asked for", () => {
    const plain = line("p", "2026-12-22T22:41:00Z", { severity: null });
    expect(shows(plain, EVERYTHING)).toBe(true);
    expect(shows(plain, { ...EVERYTHING, levels: ["info"] })).toBe(false);
  });

  it("is kept in the address, and the address's is read back", () => {
    const filter = { service: "shop-orders", levels: ["warn", "error"] as const, find: "timeout" };
    const params = paramsOf({ ...filter, levels: [...filter.levels] });
    expect(params.toString()).toBe("service=shop-orders&level=warn&level=error&find=timeout");
    expect(filterOf(params)).toEqual({ ...filter, levels: ["warn", "error"] });
    expect(paramsOf(EVERYTHING).toString()).toBe("");
    // levels in their own order, and none the API does not know
    expect(filterOf(new URLSearchParams("level=error&level=loud&level=debug")).levels).toEqual([
      "debug",
      "error",
    ]);
  });

  it("asks the feed and the API for the same lines, the text left to the page", () => {
    const filter = { service: "shop-orders", levels: ["error" as const], find: "timeout" };
    expect(channelsOf(filter)).toEqual({
      logs: { service: ["shop-orders"], severity: ["error"] },
    });
    expect(channelsOf(EVERYTHING)).toEqual({ logs: { service: null, severity: null } });
    expect(queryOf(filter, null)).toEqual({
      limit: HISTORY,
      service: "shop-orders",
      severity: ["error"],
    });
    expect(queryOf(EVERYTHING, "2026-12-22T22:41:00Z")).toEqual({
      limit: HISTORY,
      since: "2026-12-22T22:41:00Z",
    });
  });
});

describe("the stream", () => {
  const at = (s: number) => `2026-12-22T22:41:${String(s).padStart(2, "0")}Z`;

  it("holds the lines that come while paused, and shows them on resume", () => {
    let stream = reduce(EMPTY, { type: "arrive", lines: [line("a", at(0))] });
    stream = reduce(stream, { type: "pause", why: "scroll" });
    stream = reduce(stream, { type: "arrive", lines: [line("b", at(1)), line("c", at(2))] });
    expect(ids(stream)).toEqual(["a"]);
    expect(stream.held).toHaveLength(2);
    expect(newest(stream)).toBe(at(2));

    stream = reduce(stream, { type: "resume" });
    expect(ids(stream)).toEqual(["a", "b", "c"]);
    expect(stream.held).toEqual([]);
    expect(stream.paused).toBeNull();
  });

  it("keeps the first reason it was paused", () => {
    let stream = reduce(EMPTY, { type: "pause", why: "button" });
    stream = reduce(stream, { type: "pause", why: "scroll" });
    expect(stream.paused).toBe("button");
  });

  it("puts the first history page with the lines, and a gap's with the new ones", () => {
    let stream = reduce(EMPTY, { type: "arrive", lines: [line("c", at(5))] });
    stream = reduce(stream, {
      type: "history",
      lines: [line("a", at(1)), line("b", at(2)), line("c", at(5))],
      more: true, // older lines than these: not a gap
      since: null,
    });
    expect(ids(stream)).toEqual(["a", "b", "c"]);
    expect(stream.notices).toEqual([]);

    stream = reduce(stream, { type: "pause", why: "button" });
    stream = reduce(stream, {
      type: "history",
      lines: [line("d", at(8))],
      more: false,
      since: at(5),
    });
    expect(ids(stream)).toEqual(["a", "b", "c"]);
    expect(stream.held.map((e) => e.line.event_id)).toEqual(["d"]);
  });

  it("says so when a gap had more lines than one page", () => {
    let stream = reduce(EMPTY, {
      type: "history",
      lines: [line("z", at(9))],
      more: true,
      since: at(5),
    });
    expect(stream.notices).toHaveLength(1);
    expect(stream.notices[0]?.text).toMatch(/^More than 200 lines came .* since \d\d\D\d\d\D05/);

    for (let i = 0; i < 4; i += 1) {
      stream = reduce(stream, { type: "history", lines: [], more: true, since: at(i) });
    }
    expect(stream.notices.map((n) => n.id)).toEqual([5, 4, 3]); // the newest three

    stream = reduce(stream, { type: "dismiss", id: 4 });
    expect(stream.notices.map((n) => n.id)).toEqual([5, 3]);

    stream = reduce(stream, { type: "notice", text: "The history could not be read." });
    expect(stream.notices[0]).toEqual({ id: 6, text: "The history could not be read." });
  });

  it("starts again when the filter changes, following the new lines", () => {
    let stream = reduce(EMPTY, { type: "arrive", lines: [line("a", at(0))] });
    stream = reduce(stream, { type: "pause", why: "button" });
    stream = reduce(stream, { type: "arrive", lines: [line("b", at(1))] });
    stream = reduce(stream, { type: "reset" });
    expect(stream.lines).toEqual([]);
    expect(stream.held).toEqual([]);
    expect(stream.paused).toBeNull();
  });
});

describe("moving between the lines with the keyboard", () => {
  const view = { first: 4, last: 9 };

  it("goes from the list to the first or the last line in view", () => {
    expect(moveTo("ArrowDown", null, 20, view)).toBe(4);
    expect(moveTo("ArrowUp", null, 20, view)).toBe(9);
  });

  it("goes a line down or up from a line", () => {
    expect(moveTo("ArrowDown", 7, 20, view)).toBe(8);
    expect(moveTo("ArrowUp", 7, 20, view)).toBe(6);
  });

  it("goes to the first and the last line", () => {
    expect(moveTo("Home", 7, 20, view)).toBe(0);
    expect(moveTo("End", 7, 20, view)).toBe(19);
    expect(moveTo("Home", null, 20, view)).toBe(0);
    expect(moveTo("End", null, 20, view)).toBe(19);
  });

  it("goes nowhere past either end, or in no lines", () => {
    expect(moveTo("ArrowDown", 19, 20, view)).toBeNull();
    expect(moveTo("ArrowUp", 0, 20, view)).toBeNull();
    expect(moveTo("End", 19, 20, view)).toBeNull();
    expect(moveTo("Home", 0, 20, view)).toBeNull();
    expect(moveTo("ArrowDown", null, 0, view)).toBeNull();
  });

  it("stays inside the lines when the view is past them", () => {
    expect(moveTo("ArrowUp", null, 3, view)).toBe(2);
    expect(moveTo("ArrowDown", null, 3, view)).toBe(2);
  });

  it("knows its keys", () => {
    expect(["ArrowDown", "ArrowUp", "Home", "End"].every(isMoveKey)).toBe(true);
    expect(["Enter", " ", "Tab", "PageDown", "ArrowLeft"].some(isMoveKey)).toBe(false);
  });
});
