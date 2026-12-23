/**
 * The Live Logs page's lines (ADR 0065): the newest from /api/logs, then each line the
 * live feed sends. They are kept in time order, each once, at most MAX_LINES: the feed
 * sends a line at least once, and the history and the feed can both have it.
 */
import type { components } from "@/api/schema";
import { clock } from "@/charts/format";
import type { Channels } from "@/live/socket";

/** A line: as /api/logs answers it, or as the feed sends it, with its template's text. */
export type Line = components["schemas"]["LogLine"] & { template?: string };

export const SEVERITIES = ["debug", "info", "warn", "error", "fatal"] as const;
export type Severity = (typeof SEVERITIES)[number];

export const MAX_LINES = 5_000; // about twelve minutes of the shop at its busiest
export const HISTORY = 200; // lines one history request asks for: the API's most
const NOTICES = 3;

const FRACTION = /\.(\d+)/;

/**
 * A time as a number that sorts: microseconds since 1970. The API writes no fraction when
 * it is zero, so the text does not sort ("…:00Z" after "…:00.5Z"), and Date.parse keeps
 * milliseconds only.
 */
export function instant(iso: string): number {
  const digits = FRACTION.exec(iso)?.[1] ?? "";
  const micros = Number(digits.padEnd(6, "0").slice(3, 6));
  return Date.parse(iso) * 1_000 + micros;
}

/** A line with its time as a number. */
export interface Entry {
  at: number;
  line: Line;
}

function order(a: Entry, b: Entry): number {
  if (a.at !== b.at) return a.at - b.at;
  return a.line.event_id < b.line.event_id ? -1 : a.line.event_id > b.line.event_id ? 1 : 0;
}

/**
 * The lines with the new ones in their places, in time order, each once (by event ID),
 * and only the newest `max`. A line sent twice has one time, so the two meet in order.
 */
export function merge(into: readonly Entry[], lines: readonly Line[], max = MAX_LINES): Entry[] {
  const added = lines.map((line) => ({ at: instant(line.time), line })).sort(order);
  const out: Entry[] = [];
  let i = 0;
  let j = 0;
  for (;;) {
    const a = into[i];
    const b = added[j];
    let next: Entry;
    if (a !== undefined && (b === undefined || order(a, b) <= 0)) {
      next = a;
      i += 1;
    } else if (b !== undefined) {
      next = b;
      j += 1;
    } else break;
    if (out.at(-1)?.line.event_id !== next.line.event_id) out.push(next);
  }
  return out.length > max ? out.slice(out.length - max) : out;
}

/** What the page shows: one service or all, some levels or all, lines with some text. */
export interface Filter {
  service: string | null;
  levels: readonly Severity[];
  find: string;
}

export const EVERYTHING: Filter = { service: null, levels: [], find: "" };

/** Whether the filter lets the line through: the feed filters too, but a frame sent before
 * a change of filters can still come. A line with no level (not JSON) has none of them. */
export function shows(line: Line, filter: Filter): boolean {
  if (filter.service !== null && line.service !== filter.service) return false;
  if (filter.levels.length > 0 && !filter.levels.some((level) => level === line.severity)) {
    return false;
  }
  const find = filter.find.trim().toLowerCase();
  return find === "" || line.message.toLowerCase().includes(find);
}

/** The filter the address says: `?service=shop-orders&level=warn&level=error&find=…`. */
export function filterOf(params: URLSearchParams): Filter {
  const levels = params.getAll("level");
  return {
    service: params.get("service"),
    levels: SEVERITIES.filter((level) => levels.includes(level)),
    find: params.get("find") ?? "",
  };
}

/** The address's part for the filter; what is left out lets everything through. */
export function paramsOf(filter: Filter): URLSearchParams {
  const params = new URLSearchParams();
  if (filter.service !== null) params.set("service", filter.service);
  for (const level of filter.levels) params.append("level", level);
  if (filter.find !== "") params.set("find", filter.find);
  return params;
}

/** What the live feed is asked for; the text is the page's to find, not the feed's. */
export function channelsOf(filter: Filter): Channels {
  return {
    logs: {
      service: filter.service === null ? null : [filter.service],
      severity: filter.levels.length === 0 ? null : [...filter.levels],
    },
  };
}

/** What /api/logs is asked for: the newest lines, since `since` if given. */
export function queryOf(filter: Filter, since: string | null) {
  return {
    limit: HISTORY,
    ...(filter.service === null ? {} : { service: filter.service }),
    ...(filter.levels.length === 0 ? {} : { severity: [...filter.levels] }),
    ...(since === null ? {} : { since }),
  };
}

// ------------------------------------------------------------------ the page's state
export type Pause = "button" | "scroll";

export interface Notice {
  id: number;
  text: string;
}

export interface Stream {
  lines: readonly Entry[]; // shown, oldest first
  held: readonly Entry[]; // come while paused, shown on resume
  paused: Pause | null;
  notices: readonly Notice[]; // newest first
  noticed: number; // notices so far, for their IDs
}

export type Action =
  | { type: "reset" } // the filter changed: start again
  | { type: "arrive"; lines: readonly Line[] }
  | { type: "history"; lines: readonly Line[]; more: boolean; since: string | null }
  | { type: "pause"; why: Pause }
  | { type: "resume" }
  | { type: "notice"; text: string } // something the reader should know, such as a refusal
  | { type: "dismiss"; id: number };

export const EMPTY: Stream = { lines: [], held: [], paused: null, notices: [], noticed: 0 };

export function reduce(stream: Stream, action: Action): Stream {
  switch (action.type) {
    case "reset":
      return { ...EMPTY, notices: stream.notices, noticed: stream.noticed };
    case "arrive":
      return arrive(stream, action.lines);
    case "history": {
      // The first page goes where the lines are; a gap's lines are new ones.
      const next =
        action.since === null
          ? { ...stream, lines: merge(stream.lines, action.lines) }
          : arrive(stream, action.lines);
      if (!action.more || action.since === null) return next;
      return notice(
        next,
        `More than ${HISTORY} lines came while the live feed was away, since ` +
          `${clock(new Date(action.since))}: only the newest ${HISTORY} are shown.`,
      );
    }
    case "pause":
      return stream.paused === null ? { ...stream, paused: action.why } : stream;
    case "resume":
      return { ...stream, lines: merge(stream.lines, lineOf(stream.held)), held: [], paused: null };
    case "notice":
      return notice(stream, action.text);
    case "dismiss":
      return { ...stream, notices: stream.notices.filter((n) => n.id !== action.id) };
  }
}

function arrive(stream: Stream, lines: readonly Line[]): Stream {
  return stream.paused === null
    ? { ...stream, lines: merge(stream.lines, lines) }
    : { ...stream, held: merge(stream.held, lines) };
}

function lineOf(entries: readonly Entry[]): Line[] {
  return entries.map((entry) => entry.line);
}

function notice(stream: Stream, text: string): Stream {
  const id = stream.noticed + 1;
  return { ...stream, noticed: id, notices: [{ id, text }, ...stream.notices].slice(0, NOTICES) };
}

/** The newest line's time, of those shown or held: where a gap starts. */
export function newest(stream: Stream): string | null {
  const shown = stream.lines.at(-1);
  const held = stream.held.at(-1);
  if (shown === undefined) return held?.line.time ?? null;
  if (held === undefined) return shown.line.time;
  return (held.at > shown.at ? held : shown).line.time;
}

/** The keys that move between the lines, as a list box's do (ADR 0070). */
export type MoveKey = "ArrowDown" | "ArrowUp" | "Home" | "End";

export function isMoveKey(key: string): key is MoveKey {
  return key === "ArrowDown" || key === "ArrowUp" || key === "Home" || key === "End";
}

/**
 * The line a key moves to, of `count`: from the line `at`, or from the list itself (null),
 * where Down goes to the first line in view and Up to the last. Null: nowhere to go.
 */
export function moveTo(
  key: MoveKey,
  at: number | null,
  count: number,
  inView: { first: number; last: number },
): number | null {
  if (count === 0) return null;
  const next =
    key === "Home"
      ? 0
      : key === "End"
        ? count - 1
        : at === null
          ? key === "ArrowDown"
            ? inView.first
            : inView.last
          : key === "ArrowDown"
            ? at + 1
            : at - 1;
  const clamped = Math.min(Math.max(next, 0), count - 1);
  return clamped === at ? null : clamped;
}
