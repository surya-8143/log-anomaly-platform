/**
 * The shop's simulated shoppers (task 3.6, ADR 0019): journeys start at a rate that
 * follows a day's traffic, whether or not the shop keeps up, as real visitors would.
 *
 *   task shop:traffic                                  24 h against 127.0.0.1:8100
 *   task shop:traffic -- -e TRAFFIC_RUN_MINUTES=10     a shorter run
 *
 * Settings: src/settings.ts (TRAFFIC_* environment variables).
 */
import http from "k6/http";
import type { Options } from "k6/options";

import { pickJourney } from "./choices.ts";
import { runJourney } from "./journeys.ts";
import { startRate, stages } from "./profile.ts";
import { settingsFrom } from "./settings.ts";

const settings = settingsFrom(__ENV);

export const options: Options = {
  scenarios: {
    shoppers: {
      // An open model: new journeys start at the planned rate even when the shop is
      // slow, so that slowness shows (as queueing) instead of hiding the load.
      executor: "ramping-arrival-rate",
      timeUnit: "1m",
      startRate: startRate(settings.profile),
      stages: stages(settings.profile),
      preAllocatedVUs: Math.min(20, settings.maxVus),
      maxVUs: settings.maxVus,
      gracefulStop: "30s",
    },
  },
  // Each request's metrics carry these tags only. Not `url`: every cart has its own URLs,
  // and a time series per cart would grow k6's memory through a long run.
  systemTags: ["status", "method", "name", "scenario", "check", "error_code", "expected_response"],
  summaryTrendStats: ["avg", "p(50)", "p(95)", "max"],
};

// A 4xx is the shopper's mistake (some journeys make them on purpose), not a failure.
http.setResponseCallback(http.expectedStatuses({ min: 200, max: 499 }));

export default function (): void {
  runJourney(pickJourney(Math.random()), settings);
}
