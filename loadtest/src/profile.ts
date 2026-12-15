/**
 * The shape of the shop's traffic over time (ADR 0019): how many shopping journeys start
 * each minute, following a day of 24 hours (quiet at night, a lunchtime bump, the evening
 * peak). One simulated day can be squeezed into fewer real minutes, so that a few hours
 * of baseline cover many days of ups and downs.
 *
 * Pure: no k6 imports, so the tests can run it in Node.
 */

/** Traffic in each hour of the day (0 is midnight), as a share of the busiest hour.
 * Six hours a row, so that the day reads at a glance. */
// prettier-ignore
export const HOURLY_SHAPE: readonly number[] = [
  0.12, 0.08, 0.06, 0.05, 0.05, 0.07, // 00-05: night
  0.15, 0.28, 0.4,  0.48, 0.55, 0.65, // 06-11: morning
  0.75, 0.7,  0.58, 0.55, 0.58, 0.66, // 12-17: lunch, afternoon
  0.8,  0.92, 1,    0.9,  0.6,  0.3,  // 18-23: the evening peak
];

/** At least this many journeys a minute, even at 4 a.m.: a shop is never quite empty. */
export const MIN_PER_MINUTE = 1;

export interface Profile {
  /** One simulated day lasts this many real minutes (1440: real time). */
  readonly dayMinutes: number;
  /** Length of the run, in real minutes. */
  readonly runMinutes: number;
  /** Journeys started per minute in the busiest hour. */
  readonly peakPerMinute: number;
  /** The simulated hour the run starts at, 0 to 23. */
  readonly startHour: number;
  /** How far each hour may stray from the shape, as a share: 0.15 is ±15 %. */
  readonly wobble: number;
  /** Seeds the wobble, so that a run can be repeated exactly. */
  readonly seed: number;
}

/** One step of k6's ramping-arrival-rate executor: ramp to `target` (journeys per minute)
 * over `duration`. */
export interface Stage {
  readonly duration: string;
  readonly target: number;
}

/** Journeys per minute at the start of the run. */
export function startRate(profile: Profile): number {
  return rate(profile, profile.startHour, mulberry32(profile.seed)());
}

/** The run as stages of one simulated hour each, each ramping to the next hour's level. */
export function stages(profile: Profile): Stage[] {
  const hourMs = (profile.dayMinutes * 60_000) / 24;
  const runMs = profile.runMinutes * 60_000;
  const random = mulberry32(profile.seed);
  random(); // the start hour's draw, used by startRate
  const result: Stage[] = [];
  for (let elapsed = 0, hour = profile.startHour + 1; elapsed < runMs; hour++) {
    const duration = Math.min(hourMs, runMs - elapsed);
    result.push({ duration: `${Math.round(duration)}ms`, target: rate(profile, hour, random()) });
    elapsed += duration;
  }
  return result;
}

/** Journeys per minute at the start of `hour` (any whole number: it wraps around the day),
 * moved by the wobble according to `draw` (0 to 1). */
function rate(profile: Profile, hour: number, draw: number): number {
  const share = HOURLY_SHAPE[((hour % 24) + 24) % 24] ?? 1;
  const wobbled = share * (1 + profile.wobble * (2 * draw - 1));
  return Math.max(MIN_PER_MINUTE, Math.round(profile.peakPerMinute * wobbled));
}

/** A small seeded random number generator (mulberry32): the same seed gives the same
 * numbers, from 0 (included) to 1 (excluded). */
export function mulberry32(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4_294_967_296;
  };
}
