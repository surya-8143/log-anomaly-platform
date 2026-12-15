import { describe, expect, it } from "vitest";

import {
  HOURLY_SHAPE,
  MIN_PER_MINUTE,
  mulberry32,
  stages,
  startRate,
  type Profile,
} from "../src/profile.ts";

/** A day squeezed into an hour, for a day, at 60 journeys a minute at the peak. */
const PROFILE: Profile = {
  dayMinutes: 60,
  runMinutes: 1440,
  peakPerMinute: 60,
  startHour: 8,
  wobble: 0,
  seed: 1,
};

describe("the traffic profile", () => {
  it("has one stage per simulated hour, through the whole run", () => {
    const result = stages(PROFILE);

    expect(result).toHaveLength(24 * 24); // 24 simulated days of 24 hours
    expect(new Set(result.map((stage) => stage.duration))).toEqual(new Set(["150000ms"]));
  });

  it("ramps to each hour's level: quiet at night, busiest in the evening", () => {
    const day = stages(PROFILE).slice(0, 24);

    // Stage i ends at hour 9 + i (the run starts at 8 a.m.).
    expect(day.map((stage) => stage.target)).toEqual(
      Array.from({ length: 24 }, (_, i) =>
        Math.max(MIN_PER_MINUTE, Math.round(60 * (HOURLY_SHAPE[(9 + i) % 24] ?? 0))),
      ),
    );
    expect(startRate(PROFILE)).toBe(Math.round(60 * (HOURLY_SHAPE[8] ?? 0)));
    const busiest = day.reduce((a, b) => (b.target > a.target ? b : a));
    expect(busiest.target).toBe(60);
    expect(day.indexOf(busiest)).toBe(20 - 9); // 8 p.m.
  });

  it("never drops below one journey a minute", () => {
    const quiet = stages({ ...PROFILE, peakPerMinute: 2 });

    expect(Math.min(...quiet.map((stage) => stage.target))).toBe(MIN_PER_MINUTE);
  });

  it("cuts the last stage short to end on time", () => {
    const result = stages({ ...PROFILE, runMinutes: 4 }); // 150 s + 90 s

    expect(result.map((stage) => stage.duration)).toEqual(["150000ms", "90000ms"]);
  });

  it("wobbles each hour within its bounds, the same way for the same seed", () => {
    const wobbly = { ...PROFILE, wobble: 0.2 };
    const plain = stages(PROFILE);

    const first = stages(wobbly);
    expect(stages(wobbly)).toEqual(first);
    expect(stages({ ...wobbly, seed: 2 })).not.toEqual(first);
    first.forEach((stage, i) => {
      const level = plain[i]?.target ?? 0;
      expect(stage.target).toBeGreaterThanOrEqual(Math.floor(level * 0.8) - 1);
      expect(stage.target).toBeLessThanOrEqual(Math.ceil(level * 1.2) + 1);
    });
    expect(first.some((stage, i) => stage.target !== plain[i]?.target)).toBe(true);
  });

  it("runs in real time when a day lasts 1440 minutes", () => {
    const result = stages({ ...PROFILE, dayMinutes: 1440, runMinutes: 1440 });

    expect(result).toHaveLength(24);
    expect(result[0]?.duration).toBe("3600000ms");
  });
});

describe("mulberry32", () => {
  it("gives the same numbers for the same seed, from 0 to 1", () => {
    const a = mulberry32(42);
    const b = mulberry32(42);
    const numbers = Array.from({ length: 1000 }, () => a());

    expect(numbers).toEqual(Array.from({ length: 1000 }, () => b()));
    expect(Math.min(...numbers)).toBeGreaterThanOrEqual(0);
    expect(Math.max(...numbers)).toBeLessThan(1);
  });
});
