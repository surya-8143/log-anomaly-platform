/** The recording that is published (ADR 0111, `task replay:record`): whole, and fit for it. */
import { describe, expect, it } from "vitest";
import text from "../../replay/recording.json?raw";
import { Answers } from "./answers";
import { privateIn } from "./checks";
import { Player } from "./player";
import { fromFile, type RecordingFile, type Schemas } from "./recording";
import { storyOf } from "./story";

const recording = fromFile(JSON.parse(text) as RecordingFile);
const story = storyOf(recording);
const player = new Player(recording, () => 0);
const answers = new Answers(recording, player);

async function ask<T>(path: string): Promise<T> {
  const response = await answers.to(new Request(`http://dashboard${path}`));
  expect(response.status, path).toBe(200);
  return (await response.json()) as T;
}
const minutes = (from: number, to: number) => (to - from) / 60_000;

describe("the published recording", () => {
  it("holds nothing private", () => {
    expect(privateIn(text)).toEqual([]);
  });

  it("is small enough for the repository", () => {
    // The commit hook refuses a file of more than 1024 KB (.pre-commit-config.yaml).
    expect(new Blob([text]).size).toBeLessThanOrEqual(1_024 * 1_024);
  });

  it("tells a whole outage, with time before and after it", () => {
    if (story === null) throw new Error("no story");
    const { start, end } = player;
    expect(minutes(start, story.down)).toBeGreaterThan(1);
    expect(story.found).toBeGreaterThan(story.down);
    expect(story.closed).toBeGreaterThan(story.healed);
    expect(minutes(story.closed, end)).toBeGreaterThan(0.5);
    expect(minutes(start, end)).toBeLessThan(20);
  });

  it("answers every page from its first moment to its last", async () => {
    for (const moment of [player.start, story?.found ?? 0, player.end]) {
      player.jump(moment);
      const health = await ask<Schemas["Health"]>("/api/health");
      const end = Date.parse(health.minute?.end_at ?? "");
      const span = (hours: number, to = end) =>
        `since=${new Date(to - hours * 3_600_000).toISOString()}&until=${new Date(to).toISOString()}`;
      for (const hours of [1, 6, 24, 168]) await ask(`/api/scores?${span(hours)}`);
      const catalog = await ask<Schemas["TemplatePage"]>("/api/templates?limit=200");
      for (const hours of [1, 168])
        await ask(`/api/templates?limit=200&${span(hours, Date.parse(catalog.until))}`);
      const drift = await ask<Schemas["ScoreDrift"]>("/api/drift/scores?offset_min=0");
      for (const days of [1, 30, 90])
        await ask(`/api/drift/scores?${span(24 * days, Date.parse(drift.until))}&offset_min=0`);
      for (const path of ["models", "model-events", "retrainings", "chaos/scenarios"])
        await ask(`/api/${path}`);
      const incidents = await ask<Schemas["IncidentPage"]>("/api/incidents");
      for (const { incident_id: id } of incidents.items) await ask(`/api/incidents/${id}`);
      const faults = await ask<Schemas["FaultPage"]>("/api/chaos/faults");
      for (const { id } of faults.items) await ask(`/api/chaos/faults/${id}`);
    }
  });

  it("has the page of an incident and a fault from the moment a list shows them", async () => {
    const { incidents, faults } = recording.tables;
    for (const [at, { incident_id, status }] of incidents) {
      player.jump(Date.parse(at));
      const detail = await ask<Schemas["IncidentDetail"]>(`/api/incidents/${incident_id}`);
      expect(detail.status, `${incident_id} at ${at}`).toBe(status);
    }
    for (const [at, { id, status }] of faults) {
      player.jump(Date.parse(at));
      const detail = await ask<Schemas["FaultDetail"]>(`/api/chaos/faults/${id}`);
      expect(detail.status, `fault ${id} at ${at}`).toBe(status);
    }
  });

  it("has the lines of each trace that its incident links to", async () => {
    player.jump(player.end);
    const detail = await ask<Schemas["IncidentDetail"]>(`/api/incidents/${story?.incident}`);
    const traces = detail.anomalies.map((row) => row.trace_id).filter((id) => id !== null);
    expect(traces.length).toBeGreaterThan(0);
    for (const id of traces) {
      const page = await ask<Schemas["LogPage"]>(`/api/logs?trace_id=${id}&order=oldest`);
      expect(page.items.length, id).toBeGreaterThan(0);
    }
  });

  it("begins with a page of lines, and shows the outage's errors", async () => {
    player.jump(player.start);
    const first = await ask<Schemas["LogPage"]>("/api/logs?limit=200");
    expect(first.items.length).toBeGreaterThan(20);
    player.jump(story?.found ?? 0);
    const errors = await ask<Schemas["LogPage"]>("/api/logs?limit=200&severity=error");
    expect(errors.items.length).toBeGreaterThan(0);
  });
});
