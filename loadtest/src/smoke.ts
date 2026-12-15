/**
 * A quick check of every journey against a running shop (`task shop:traffic-smoke`):
 * each journey 10 times, without pauses. It fails unless every check passes and no
 * request fails, so a change that breaks a journey, or the shop, is seen at once.
 */
import http from "k6/http";
import type { Options, Scenario } from "k6/options";

import { JOURNEY_MIX, type Journey } from "./choices.ts";
import { runJourney } from "./journeys.ts";
import { settingsFrom } from "./settings.ts";

const RUNS = 10;
const settings = settingsFrom({ TRAFFIC_THINK_SCALE: "0", ...__ENV });
const journeys = JOURNEY_MIX.map(([journey]) => journey);

export const options: Options = {
  scenarios: Object.fromEntries(
    journeys.map((journey): [string, Scenario] => [
      journey,
      {
        executor: "shared-iterations",
        vus: 2,
        iterations: RUNS,
        maxDuration: "2m",
        env: { JOURNEY: journey },
      },
    ]),
  ),
  thresholds: {
    checks: ["rate==1"],
    http_req_failed: ["rate==0"],
    // Every journey ran all its runs.
    ...Object.fromEntries(
      journeys.map((journey) => [`iterations{scenario:${journey}}`, [`count==${RUNS}`]]),
    ),
  },
  systemTags: ["status", "method", "name", "scenario", "check", "error_code", "expected_response"],
};

http.setResponseCallback(http.expectedStatuses({ min: 200, max: 499 }));

export default function (): void {
  runJourney(__ENV["JOURNEY"] as Journey, settings);
}
