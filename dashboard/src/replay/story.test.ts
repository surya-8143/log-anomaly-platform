import { describe, expect, it } from "vitest";
import { T0, at } from "@/test/data";
import { FOUND, recording } from "@/test/recording";
import { partAt, skip, storyOf, words, type Story } from "./story";

const minute = (n: number) => T0 + n * 60_000;
const story = storyOf(recording()) as Story;

describe("the recording's story", () => {
  it("is read from what was recorded", () => {
    expect(story).toEqual({
      down: minute(2),
      healed: minute(3),
      found: minute(3.5),
      closed: minute(8),
      incident: FOUND.incident_id,
      took: 84_000,
    });
  });

  it("has four parts", () => {
    const parts = [0, 1.99, 2, 3.49, 3.5, 7.9, 8, 10].map((n) => partAt(story, minute(n)));
    expect(parts).toEqual([
      "before",
      "before",
      "down",
      "down",
      "found",
      "found",
      "closed",
      "closed",
    ]);
  });

  it("is told with its times and its measured length", () => {
    expect(words(story, "before")).toContain("09:32:00");
    expect(words(story, "down")).toContain("went down at 09:32:00");
    expect(words(story, "found")).toContain("Found 1 min 24 s after");
    expect(words(story, "closed")).toContain("came back at 09:33:00");
  });

  it("goes from each part to the next one, and lands in it", () => {
    const to = (part: Parameters<typeof skip>[1]) => skip(story, part)?.to ?? 0;
    expect(minute(2) - to("before")).toBe(3_000); // a moment before, to see it happen
    expect(partAt(story, to("down"))).toBe("found");
    expect(partAt(story, to("found"))).toBe("closed");
    expect(skip(story, "closed")).toBeNull();
  });

  it("is none without the fault, or when no incident took it", () => {
    expect(storyOf(recording({ fault: 7 }))).toBeNull();
    const made = recording();
    const missed = { ...made, tables: { ...made.tables, incidents: [] } };
    expect(storyOf(missed)).toBeNull();
    const open = made.tables.incidents.filter(([seen]) => seen !== at(8));
    expect(storyOf({ ...made, tables: { ...made.tables, incidents: open } })).toBeNull();
  });
});
