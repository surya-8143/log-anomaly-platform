/**
 * What happens in the recording, and when (ADR 0111): the bar under the page tells it and
 * jumps from one part to the next. Everything is read from what was recorded.
 */
import { clock, duration } from "@/charts/format";
import type { Recording } from "./recording";

/** The recording's moments, in ms since 1970. */
export interface Story {
  down: number; // the fault was injected
  healed: number;
  found: number; // the first look at the platform that showed the incident
  closed: number; // the first one that showed it resolved
  incident: string;
  took: number; // how long the platform needed to notice, as it measured that itself
}

export type Part = "before" | "down" | "found" | "closed";

/** The recording's story, or null if its fault was not found: then there is none to tell. */
export function storyOf({ fault, tables }: Recording): Story | null {
  const last = tables.fault.findLast(([, row]) => row.id === fault)?.[1];
  const incident = last?.incidents[0]?.incident_id;
  const seen = tables.incidents.filter(([, row]) => row.incident_id === incident);
  const found = seen[0]?.[0];
  const closed = seen.find(([, row]) => row.status === "resolved")?.[0];
  if (
    last?.started_at == null ||
    last.ended_at === null ||
    last.time_to_detect_s === null ||
    incident === undefined ||
    found === undefined ||
    closed === undefined
  )
    return null;
  return {
    down: Date.parse(last.started_at),
    healed: Date.parse(last.ended_at),
    found: Date.parse(found),
    closed: Date.parse(closed),
    incident,
    took: last.time_to_detect_s * 1_000,
  };
}

export function partAt(story: Story, now: number): Part {
  if (now < story.down) return "before";
  if (now < story.found) return "down";
  return now < story.closed ? "found" : "closed";
}

const time = (ms: number) => clock(new Date(ms));

/** What the reader sees in this part, and what to look at. */
export function words(story: Story, part: Part): string {
  switch (part) {
    case "before":
      return `The shop runs as usual. At ${time(story.down)} its database goes down.`;
    case "down":
      return `The shop's database went down at ${time(story.down)}: see the errors in Live Logs. The models judge each request and each minute once it is over.`;
    case "found":
      return `Found ${duration(story.took)} after the database went down: the platform opened an incident by itself.`;
    case "closed":
      return `The database came back at ${time(story.healed)}, and after three normal minutes the platform closed the incident.`;
  }
}

const LEAD_MS = 3_000; // a jump to the outage lands a moment before it

/** Where the bar's button goes from here, and what it says; null in the last part. */
export function skip(story: Story, part: Part): { label: string; to: number } | null {
  switch (part) {
    case "before":
      return { label: "Skip to the outage", to: story.down - LEAD_MS };
    case "down":
      return { label: "Skip to the alarm", to: story.found };
    case "found":
      return { label: "Skip to its end", to: story.closed };
    case "closed":
      return null;
  }
}
