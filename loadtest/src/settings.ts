/**
 * The traffic generator's settings: environment variables (`k6 run -e NAME=value`, or the
 * container's environment), with defaults for the laptop. A value that is not valid
 * stops the run with a message that names the variable.
 *
 * Each name starts with TRAFFIC_: a local k6 run sees the whole system environment,
 * where a plain BASE_URL or SEED could belong to something else.
 */
import type { Profile } from "./profile.ts";

export interface TrafficSettings {
  /** The storefront, without a trailing slash. */
  readonly baseUrl: string;
  readonly profile: Profile;
  /** Multiplies the pauses between a shopper's steps: 1 is 1 to 5 s, 0 is none. */
  readonly thinkScale: number;
  /** Shoppers at the same time, at most. Past this, k6 drops new journeys and counts
   * them (dropped_iterations), as when visitors give up on a shop that is too slow. */
  readonly maxVus: number;
}

type Env = Readonly<Record<string, string | undefined>>;

export function settingsFrom(env: Env): TrafficSettings {
  return {
    baseUrl: baseUrl(env, "TRAFFIC_BASE_URL", "http://127.0.0.1:8100"),
    profile: {
      dayMinutes: number(env, "TRAFFIC_DAY_MINUTES", 60, 1, 1440),
      runMinutes: number(env, "TRAFFIC_RUN_MINUTES", 1440, 1, 10_080),
      peakPerMinute: number(env, "TRAFFIC_PEAK_PER_MINUTE", 60, 1, 6000),
      startHour: number(env, "TRAFFIC_START_HOUR", 8, 0, 23, true),
      wobble: number(env, "TRAFFIC_WOBBLE", 0.15, 0, 0.9),
      seed: number(env, "TRAFFIC_SEED", 1, 0, 2 ** 32 - 1, true),
    },
    thinkScale: number(env, "TRAFFIC_THINK_SCALE", 1, 0, 10),
    maxVus: number(env, "TRAFFIC_MAX_VUS", 100, 1, 1000, true),
  };
}

function number(
  env: Env,
  name: string,
  fallback: number,
  min: number,
  max: number,
  whole = false,
): number {
  const raw = env[name];
  if (raw === undefined || raw === "") {
    return fallback;
  }
  const value = Number(raw);
  if (
    !Number.isFinite(value) ||
    (whole && !Number.isInteger(value)) ||
    value < min ||
    value > max
  ) {
    const kind = whole ? "a whole number" : "a number";
    throw new Error(`${name} must be ${kind} from ${min} to ${max}, got "${raw}"`);
  }
  return value;
}

function baseUrl(env: Env, name: string, fallback: string): string {
  const raw = env[name] || fallback;
  if (!/^https?:\/\/[^/\s]+/.test(raw)) {
    throw new Error(`${name} must be a URL such as http://127.0.0.1:8100, got "${raw}"`);
  }
  return raw.replace(/\/+$/, "");
}
