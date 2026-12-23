/**
 * What the API's load test asks (task 8.2, ADR 0076): the dashboard's reads, each as the
 * dashboard sends it with the API's defaults, in turn. Pure, so Vitest tests it; api.ts
 * runs it in k6.
 */

/** IDs found in the stored data, for the routes that need one. */
export interface Found {
  traceIds: string[];
  incidentIds: string[];
}

export interface Route {
  name: string;
  /** The path and query of the `n`th request of this route; null if it needs an ID none has. */
  path(found: Found, n: number): string | null;
}

/** The dashboard's trace page and log history ask for this many lines at once. */
export const HISTORY = 200;

function nth(ids: readonly string[], n: number, path: (id: string) => string): string | null {
  const id = ids[n % Math.max(1, ids.length)];
  return id === undefined ? null : path(encodeURIComponent(id));
}

export const ROUTES: readonly Route[] = [
  { name: "health", path: () => "/api/health" }, // every page's status
  { name: "scores", path: () => "/api/scores" }, // Overview's charts: the last hour
  { name: "logs", path: () => `/api/logs?limit=${HISTORY}` }, // Live Logs' history
  // A search for a word in about 1 % of the lines, and one in about 2 of 3 (ADR 0050).
  { name: "logs_rare_word", path: () => `/api/logs?q=declined&limit=${HISTORY}` },
  { name: "logs_common_word", path: () => `/api/logs?q=completed&limit=${HISTORY}` },
  {
    name: "logs_of_a_trace", // the trace page
    path: (found, n) =>
      nth(found.traceIds, n, (id) => `/api/logs?trace_id=${id}&order=oldest&limit=${HISTORY}`),
  },
  { name: "templates", path: () => "/api/templates" }, // the last day's counts
  { name: "anomalies", path: () => "/api/anomalies" },
  { name: "incidents", path: () => "/api/incidents" },
  {
    name: "incident",
    path: (found, n) => nth(found.incidentIds, n, (id) => `/api/incidents/${id}`),
  },
  { name: "drift", path: () => "/api/drift/scores" }, // the Models page's chart
  { name: "model_events", path: () => "/api/model-events" },
];

/** The routes that can be asked with what was found, in ROUTES' order. */
export function usable(found: Found): string[] {
  return ROUTES.filter((route) => route.path(found, 0) !== null).map((route) => route.name);
}

/** The route of the `n`th request of a step: each in turn, so each gets the same share. */
export function routeOf(n: number, names: readonly string[]): Route {
  const name = names[n % names.length];
  const route = ROUTES.find((r) => r.name === name);
  if (route === undefined) throw new Error(`no route ${String(name)}`);
  return route;
}

/** The distinct, non-empty values of `key` in `items`, in order: IDs from a page. */
export function idsOf(items: readonly Record<string, unknown>[], key: string): string[] {
  const ids = items.map((item) => item[key]).filter((v): v is string => typeof v === "string");
  return [...new Set(ids.filter((id) => id !== ""))];
}
