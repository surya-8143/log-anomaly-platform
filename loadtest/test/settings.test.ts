import { describe, expect, it } from "vitest";

import { settingsFrom } from "../src/settings.ts";

describe("settingsFrom", () => {
  it("has defaults for the laptop: a day an hour, for 24 hours", () => {
    expect(settingsFrom({})).toEqual({
      baseUrl: "http://127.0.0.1:8100",
      profile: {
        dayMinutes: 60,
        runMinutes: 1440,
        peakPerMinute: 60,
        startHour: 8,
        wobble: 0.15,
        seed: 1,
      },
      thinkScale: 1,
      maxVus: 100,
    });
  });

  it("reads every setting from the environment", () => {
    const settings = settingsFrom({
      TRAFFIC_BASE_URL: "http://shop-storefront:8100/",
      TRAFFIC_DAY_MINUTES: "1440",
      TRAFFIC_RUN_MINUTES: "30",
      TRAFFIC_PEAK_PER_MINUTE: "120",
      TRAFFIC_START_HOUR: "0",
      TRAFFIC_WOBBLE: "0",
      TRAFFIC_SEED: "7",
      TRAFFIC_THINK_SCALE: "0.5",
      TRAFFIC_MAX_VUS: "50",
    });

    expect(settings).toEqual({
      baseUrl: "http://shop-storefront:8100", // trailing slash dropped
      profile: {
        dayMinutes: 1440,
        runMinutes: 30,
        peakPerMinute: 120,
        startHour: 0,
        wobble: 0,
        seed: 7,
      },
      thinkScale: 0.5,
      maxVus: 50,
    });
  });

  it.each([
    [{ TRAFFIC_DAY_MINUTES: "0" }, /TRAFFIC_DAY_MINUTES must be a number from 1 to 1440, got "0"/],
    [{ TRAFFIC_RUN_MINUTES: "a day" }, /TRAFFIC_RUN_MINUTES must be a number/],
    [{ TRAFFIC_START_HOUR: "7.5" }, /TRAFFIC_START_HOUR must be a whole number from 0 to 23/],
    [{ TRAFFIC_START_HOUR: "24" }, /TRAFFIC_START_HOUR must be a whole number/],
    [{ TRAFFIC_WOBBLE: "1" }, /TRAFFIC_WOBBLE must be a number from 0 to 0.9/],
    [{ TRAFFIC_MAX_VUS: "Infinity" }, /TRAFFIC_MAX_VUS must be a whole number/],
    [{ TRAFFIC_BASE_URL: "storefront:8100" }, /TRAFFIC_BASE_URL must be a URL/],
  ])("names the variable when %o is not valid", (env, message) => {
    expect(() => settingsFrom(env)).toThrow(message);
  });
});
