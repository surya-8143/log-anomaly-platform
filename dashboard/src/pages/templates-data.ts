/**
 * The Templates page's data (PLAN 7.2, ADR 0067): log-ingestor's catalog of patterns, with
 * each one's lines in a span that ends at the newest log line, sorted and found by the
 * address (`/templates?sort=newest&find=payment`); and when each was first seen, the first
 * sign of drift: a new template is something the shop never wrote before.
 */
import type { components } from "@/api/schema";
import type { Point } from "@/charts/geometry";

export type Template = components["schemas"]["Template"];
type TemplatePage = components["schemas"]["TemplatePage"];

const HOUR = 3_600_000;

/** The spans the page offers, up to the end of the newest log line's minute. */
export const RANGES = [
  { key: "1h", label: "1 hour", ms: HOUR },
  { key: "24h", label: "24 hours", ms: 24 * HOUR }, // the API's own, unless asked
  { key: "7d", label: "7 days", ms: 7 * 24 * HOUR }, // the longest it answers
] as const;
export type RangeKey = (typeof RANGES)[number]["key"];
export const DEFAULT_RANGE: RangeKey = "24h";

export const SORTS = [
  { key: "lines", label: "Most lines" },
  { key: "newest", label: "Newest first" },
  { key: "learned", label: "In the order learned" },
] as const;
export type Sort = (typeof SORTS)[number]["key"];

export const PAGE = 200; // templates a page asks for: the API's most
export const MOST_PAGES = 10; // so at most 2,000 templates

// ------------------------------------------------------------------ the address
export interface TemplateView {
  range: RangeKey;
  sort: Sort;
  find: string; // "" finds every one
}

function oneOf<T extends string>(values: readonly { key: T }[], text: string | null, or: T): T {
  return values.find((v) => v.key === text)?.key ?? or;
}

/** The view from the address; unknown words give the defaults. */
export function viewOf(params: URLSearchParams): TemplateView {
  return {
    range: oneOf(RANGES, params.get("span"), DEFAULT_RANGE),
    sort: oneOf(SORTS, params.get("sort"), "lines"),
    find: params.get("find") ?? "",
  };
}

/** The address's part for a view; the defaults are left out. */
export function paramsOf(view: TemplateView): URLSearchParams {
  const params = new URLSearchParams();
  if (view.range !== DEFAULT_RANGE) params.set("span", view.range);
  if (view.sort !== "lines") params.set("sort", view.sort);
  if (view.find !== "") params.set("find", view.find);
  return params;
}

/** A span's length. */
export function rangeMs(range: RangeKey): number {
  return RANGES.find((r) => r.key === range)?.ms ?? 24 * HOUR;
}

// ------------------------------------------------------------------ reading
export interface Catalog {
  since: string;
  until: string;
  items: Template[];
  complete: boolean; // false: there were more than MOST_PAGES pages
}

/** Every template, page after page (`read` asks for the one after `cursor`), at most MOST_PAGES. */
export async function everyTemplate(
  read: (cursor: string | null) => Promise<TemplatePage>,
): Promise<Catalog> {
  let page = await read(null);
  const { since, until } = page;
  const items = [...page.items];
  for (let pages = 1; page.next !== null; pages += 1) {
    if (pages === MOST_PAGES) return { since, until, items, complete: false };
    page = await read(page.next);
    items.push(...page.items);
  }
  return { since, until, items, complete: true };
}

// ------------------------------------------------------------------ the list
/** The templates `find` names (in their text, case aside, or by ID), sorted. */
export function shown(templates: readonly Template[], view: TemplateView): Template[] {
  const find = view.find.trim().toLowerCase();
  const found =
    find === ""
      ? [...templates]
      : templates.filter(
          (t) => t.template.toLowerCase().includes(find) || String(t.template_id) === find,
        );
  const order: Record<Sort, (a: Template, b: Template) => number> = {
    lines: (a, b) => b.lines - a.lines || a.template_id - b.template_id,
    newest: (a, b) =>
      Date.parse(b.first_seen) - Date.parse(a.first_seen) || b.template_id - a.template_id,
    learned: (a, b) => a.template_id - b.template_id,
  };
  return found.sort(order[view.sort]);
}

/** A template's text in pieces: what its lines all say, and the `<*>` where they differ. */
export function pieces(text: string): { text: string; wild: boolean }[] {
  return text
    .split("<*>")
    .flatMap((part, i) => [
      ...(i > 0 ? [{ text: "<*>", wild: true }] : []),
      ...(part === "" ? [] : [{ text: part, wild: false }]),
    ]);
}

/** Every line in the span: the templates' lines added up. */
export function totalLines(templates: readonly Template[]): number {
  return templates.reduce((sum, t) => sum + t.lines, 0);
}

const PERCENT = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 1 });

/** A template's share of the lines: "69.9%"; under a tenth of a percent, said so, not "0%". */
export function shareOf(lines: number, total: number): string {
  if (total === 0) return "–";
  if (lines > 0 && lines / total < 0.0005) return "<0.1%";
  return PERCENT.format(lines / total);
}

/** Whether the parser widened the pattern after it first saw it (more of it became <*>). */
export function widened(template: Template): boolean {
  return Date.parse(template.updated_at) > Date.parse(template.first_seen);
}

// ------------------------------------------------------------------ first seen
/**
 * How many templates were known at each moment, as a step line: one more at each first
 * sighting, held to `until`. A flat line is a shop writing what it always wrote.
 */
export function learned(templates: readonly Template[], until: string): Point[] {
  const times = templates.map((t) => Date.parse(t.first_seen)).sort((a, b) => a - b);
  const points = times.map((t, i) => ({ t, v: i + 1 }));
  const end = Date.parse(until);
  const final = points.at(-1);
  return final === undefined || final.t >= end ? points : [...points, { t: end, v: final.v }];
}

/** The learned line's span: from a little before the first template to `until`. */
export function learnedDomain(templates: readonly Template[], until: string): [number, number] {
  const end = Date.parse(until);
  const first = Math.min(end, ...templates.map((t) => Date.parse(t.first_seen)));
  return [first - Math.max(60_000, (end - first) * 0.02), end];
}

/** The templates first seen at or after `time`, the oldest first. */
export function seenSince(templates: readonly Template[], time: number): Template[] {
  return templates
    .filter((t) => Date.parse(t.first_seen) >= time)
    .sort((a, b) => Date.parse(a.first_seen) - Date.parse(b.first_seen));
}
