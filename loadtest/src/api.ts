/**
 * The API's latency (task 8.2, ADR 0076): the dashboard's reads at rising rates, after
 * ingest.ts filled platform-db. deploy/tests/test_perf.py runs it in the perf project's
 * k6 container (`task perf`), which reaches platform-api by its Compose name.
 *
 * `setup` signs in once as the demo viewer (one argon2 check) and finds IDs in the stored
 * data. Each step, `api_<rate>`, asks the routes of api-data.ts in turn at that many
 * requests a second, each request tagged with its route (`name`). handleSummary writes
 * every step's numbers to /results/api.json, by step and route.
 *
 * Settings: PERF_API_RATES (requests a second, comma-separated), PERF_API_STEP_S, PERF_API.
 */
import exec from "k6/execution";
import http from "k6/http";
import { Counter } from "k6/metrics";
import type { Options, Scenario } from "k6/options";
import { fail } from "k6";

import { HISTORY, ROUTES, idsOf, routeOf, usable, type Found } from "./api-data.ts";
import { stepsOf } from "./ingest-data.ts";

const RATES = (__ENV["PERF_API_RATES"] ?? "10,25,50,100,200,400").split(",").map(Number);
const STEP_S = Number(__ENV["PERF_API_STEP_S"] ?? "60");
const API = __ENV["PERF_API"] ?? "http://platform-api:8150";

const failed = new Counter("api_failed");

const steps = stepsOf(RATES, STEP_S);
const scenarios: Record<string, Scenario> = {};
for (const step of steps) {
  scenarios[`api_${step.rate}`] = {
    // An open model: requests start at the rate whether or not the API keeps up, as
    // dashboards' requests do.
    executor: "constant-arrival-rate",
    exec: "ask",
    rate: step.rate,
    timeUnit: "1s",
    startTime: `${step.startS}s`,
    duration: `${step.durationS}s`,
    preAllocatedVUs: 20,
    maxVUs: 200, // past it, a request that cannot start is dropped and counted
    tags: { step: String(step.rate) },
  };
}

// Thresholds that always pass: k6's summary reports a tag's values only when one names it
// (and then zeros for a route never asked, so each route's requests are counted too).
const thresholds: Record<string, string[]> = {};
for (const rate of RATES) {
  thresholds[`http_reqs{step:${rate}}`] = ["count>=0"];
  thresholds[`api_failed{step:${rate}}`] = ["count>=0"];
  thresholds[`dropped_iterations{scenario:api_${rate}}`] = ["count>=0"];
  thresholds[`http_req_duration{step:${rate}}`] = ["max<1e15"];
  for (const route of ROUTES) {
    thresholds[`http_req_duration{step:${rate},name:${route.name}}`] = ["max<1e15"];
    thresholds[`http_reqs{step:${rate},name:${route.name}}`] = ["count>=0"];
    thresholds[`api_failed{step:${rate},name:${route.name}}`] = ["count>=0"];
  }
}

export const options: Options = {
  scenarios,
  thresholds,
  systemTags: ["status", "method", "name", "scenario", "expected_response", "error_code"],
  summaryTrendStats: ["avg", "min", "max", "p(50)", "p(95)", "p(99)"],
  setupTimeout: "60s",
};

interface Setup {
  token: string;
  found: Found;
  routes: string[];
}

/** Signs in as the demo viewer, and finds trace and incident IDs in the stored data. */
export function setup(): Setup {
  const signedIn = http.post(`${API}/api/auth/demo`, null, { tags: { name: "setup" } });
  if (signedIn.status !== 200) fail(`the demo sign-in answered ${signedIn.status}`);
  const token = String(signedIn.json("access_token"));
  const params = { headers: { Authorization: `Bearer ${token}` }, tags: { name: "setup" } };
  const page = (path: string): Record<string, unknown>[] => {
    const answer = http.get(`${API}${path}`, params);
    if (answer.status !== 200) fail(`${path} answered ${answer.status}`);
    return answer.json("items") as Record<string, unknown>[];
  };
  const found = {
    traceIds: idsOf(page(`/api/logs?limit=${HISTORY}`), "trace_id"),
    incidentIds: idsOf(page("/api/incidents?limit=50"), "incident_id"),
  };
  return { token, found, routes: usable(found) };
}

/** One request: the next route in turn, as the demo viewer. */
export function ask(data: Setup): void {
  const n = exec.scenario.iterationInTest;
  const route = routeOf(n, data.routes);
  const path = route.path(data.found, Math.floor(n / data.routes.length)) ?? "/api/health";
  const answer = http.get(`${API}${path}`, {
    headers: { Authorization: `Bearer ${data.token}` },
    tags: { name: route.name },
  });
  if (answer.status !== 200) failed.add(1, { name: route.name });
}

export function handleSummary(data: object): Record<string, string> {
  return {
    "/results/api.json": JSON.stringify(
      { rates: RATES, stepS: STEP_S, routes: ROUTES.map((route) => route.name), summary: data },
      null,
      1,
    ),
    stdout: `api: ${RATES.length} steps of ${STEP_S} s; summary in /results/api.json\n`,
  };
}
