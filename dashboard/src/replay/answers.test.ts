import { describe, expect, it } from "vitest";
import { T0, at } from "@/test/data";
import { FAULT, FOUND, recording } from "@/test/recording";
import { Answers, MINUTES_MS } from "./answers";
import { Player } from "./player";
import type { Schemas } from "./recording";

/** The replay at a minute of the made-up recording. */
function watching(minute = 0) {
  const made = recording();
  const player = new Player(made, () => 0);
  player.jump(T0 + minute * 60_000);
  const answers = new Answers(made, player);
  const ask = async <T>(path: string, body?: object) => {
    const init = body === undefined ? {} : { method: "POST", body: JSON.stringify(body) };
    const response = await answers.to(new Request(`http://dashboard${path}`, init));
    const text = await response.text();
    return { status: response.status, body: (text === "" ? null : JSON.parse(text)) as T };
  };
  return { player, ask };
}
type Page<T> = { items: T[]; next: string | null };

describe("signing in", () => {
  it("is done: a visitor is the demo, until they sign out", async () => {
    const { ask } = watching();
    const demo = { username: "demo", role: "viewer" };
    expect((await ask("/api/auth/refresh", {})).body).toMatchObject({ user: demo });
    expect(await ask("/api/auth/logout", {})).toEqual({ status: 204, body: null });
    expect((await ask("/api/auth/refresh", {})).status).toBe(401);
    expect((await ask("/api/auth/demo", {})).body).toMatchObject({ user: demo });
    expect((await ask("/api/auth/refresh", {})).status).toBe(200);
  });

  it("with a password is refused, since nobody could check it", async () => {
    const { ask } = watching();
    const refused = await ask<Schemas["Problem"]>("/api/auth/login", { username: "admin" });
    expect(refused.status).toBe(403);
    expect(refused.body).toMatchObject({ title: "Forbidden", status: 403, errors: null });
    expect(refused.body.detail).toContain("recording");
  });
});

describe("what was so at the moment that is played", () => {
  it("is each answer's last one by then", async () => {
    for (const [minute, end] of [
      [0, at(1)],
      [1.2, at(1)],
      [1.3, at(2)],
      [9, at(2)],
    ] as const) {
      const { body } = await watching(minute).ask<Schemas["Health"]>("/api/health");
      expect(body.minute?.end_at).toBe(end);
    }
  });

  it("is an incident that is not there yet, then open, then resolved", async () => {
    const status = async (minute: number) => {
      const { ask } = watching(minute);
      const list = (await ask<Page<Schemas["Incident"]>>("/api/incidents")).body.items;
      const one = await ask<Schemas["IncidentDetail"]>(`/api/incidents/${FOUND.incident_id}`);
      return [list.find((row) => row.incident_id === FOUND.incident_id)?.status, one.body.status];
    };
    expect(await status(3.4)).toEqual([undefined, 404]); // the problem's own status
    expect(await status(3.5)).toEqual(["open", "open"]);
    expect(await status(8)).toEqual(["resolved", "resolved"]);
  });

  it("is a fault that is read at the player's time", async () => {
    const { body } = await watching(2.5).ask<Schemas["FaultDetail"]>(`/api/chaos/faults/${FAULT}`);
    expect(body).toMatchObject({ status: "running", verdict: "watching" });
    expect(Date.parse(body.checked_at)).toBe(T0 + 150_000);
  });
});

describe("lists", () => {
  it("are filtered and ordered as the API does", async () => {
    const { ask } = watching(9);
    const ids = async (query: string) =>
      (await ask<Page<Schemas["Incident"]>>(`/api/incidents?${query}`)).body.items.map((row) =>
        Number(`0x${row.incident_id}`),
      );
    expect(await ids("")).toEqual([1, 2, 3]); // the newest first
    expect(await ids("severity=major")).toEqual([2]);
    expect(await ids("status=open")).toEqual([]);
    expect(await ids("service=shop-orders")).toEqual([2]);
    expect(await ids(`since=${at(-20)}&until=${at(2)}`)).toEqual([2]); // from, until before
    expect(await ids("limit=5&severity=minor&status=resolved")).toEqual([3]);
  });

  it("come in pages, the last without a next", async () => {
    const { ask } = watching(9);
    const first = await ask<Page<Schemas["Incident"]>>("/api/incidents?limit=2");
    expect(first.body.items).toHaveLength(2);
    const next = encodeURIComponent(first.body.next ?? "");
    const second = await ask<Page<Schemas["Incident"]>>(`/api/incidents?limit=2&cursor=${next}`);
    expect(second.body.items).toHaveLength(1);
    expect(second.body.next).toBeNull();
    const events = await ask<Page<object>>("/api/model-events?limit=20");
    expect(events.body).toEqual({ items: [], next: null });
  });

  it("of anomalies hold those found by then", async () => {
    const ids = async (minute: number, query = "") => {
      const path = `/api/anomalies?limit=200${query}`;
      const { body } = await watching(minute).ask<Page<Schemas["Anomaly"]>>(path);
      return body.items.map((row) => row.anomaly_id);
    };
    expect(await ids(3)).toEqual(["a1"]);
    expect(await ids(4)).toEqual(["a3", "a2", "a1"]);
    expect(await ids(4, "&kind=trace")).toEqual(["a3"]);
    expect(await ids(4, "&service=shop-storefront")).toEqual(["a3"]);
    expect(await ids(4, `&since=${at(1)}`)).toEqual(["a3", "a2"]);
  });
});

describe("the lines", () => {
  type Logs = Page<Schemas["LogLine"]>;

  it("are the newest that had come, without what only the feed sends", async () => {
    const { body } = await watching(1).ask<Logs>("/api/logs?limit=3");
    // Each came a second after it was written.
    expect(body.items.map((line) => line.time)).toEqual([at(59 / 60), at(58 / 60), at(57 / 60)]);
    expect(body.items[0]).not.toHaveProperty("template");
    expect(body.items[0]).not.toHaveProperty("stream");
    expect(body.next).not.toBeNull();
  });

  it("are found by service, level, span and trace", async () => {
    const { ask } = watching(9);
    const count = async (query: string) =>
      (await ask<Logs>(`/api/logs?limit=200&${query}`)).body.items.length;
    expect(await count(`since=${at(1)}&until=${at(2)}`)).toBe(60);
    expect(await count(`since=${at(1)}&until=${at(2)}&service=shop-orders`)).toBe(6);
    expect(await count("severity=error")).toBe(6);
    expect(await count("severity=error&severity=fatal")).toBe(6);
    expect(await count("severity=warn")).toBe(0);
    expect(await count("trace_id=trace-120")).toBe(1);
  });

  it("are the oldest first when asked", async () => {
    const { body } = await watching(9).ask<Logs>(`/api/logs?order=oldest&limit=2&since=${at(0)}`);
    expect(body.items.map((line) => line.time)).toEqual([at(0), at(1 / 60)]);
  });
});

describe("the charts", () => {
  type Scores = Schemas["Scores"];
  const span = (end: number, ms: number) =>
    `since=${new Date(T0 + end * 60_000 - ms).toISOString()}&until=${at(end)}`;

  it("have a bin a minute for up to six hours, those that were scored", async () => {
    const { body } = await watching(3.3).ask<Scores>(`/api/scores?${span(3, 3_600_000)}`);
    expect(body).toMatchObject({ step_s: 60, until: at(3) });
    expect(body.items).toHaveLength(120); // an hour of two services
    expect(body.items.at(-1)).toMatchObject({ service: "shop-storefront", alert: true });
    expect(body.items.at(-2)).toMatchObject({ service: "shop-orders", start_at: at(2) });
    const early = await watching(3.2).ask<Scores>(`/api/scores?${span(3, 3_600_000)}`);
    expect(early.body.items).toHaveLength(118); // the minute is over, but nobody has judged it
    expect((await watching(3).ask(`/api/scores?${span(3, MINUTES_MS)}`)).status).toBe(200);
  });

  it("of a longer time are given as they were recorded", async () => {
    const { body } = await watching(3).ask<Scores>(`/api/scores?${span(3, 86_400_000)}`);
    expect(body).toMatchObject({ step_s: 240, until: at(0) });
    expect((await watching(3).ask(`/api/scores?${span(3, 7 * 86_400_000)}`)).status).toBe(404);
  });

  it("of drift and templates are those of the span asked for", async () => {
    const { ask } = watching();
    expect((await ask("/api/drift/scores?offset_min=330")).status).toBe(200);
    const hour = await ask<Schemas["TemplatePage"]>(
      `/api/templates?limit=200&${span(0, 3_600_000)}`,
    );
    expect(hour.body).toMatchObject({ since: at(-60), next: null });
    expect(hour.body.items).toHaveLength(2);
    const day = await ask<Schemas["TemplatePage"]>("/api/templates?limit=1");
    expect(day.body).toMatchObject({ since: at(-1_440), next: "1" });
  });
});

describe("starting a fault", () => {
  const start = (minute: number, scenario: string) => {
    const { player, ask } = watching(minute);
    return ask<Schemas["Fault"] | Schemas["Problem"]>("/api/chaos/faults", { scenario }).then(
      (answer) => ({ ...answer, now: player.now() }),
    );
  };

  it("goes to the moment when it was started", async () => {
    const { status, body, now } = await start(0.5, "db_outage");
    expect(status).toBe(201);
    expect(body).toMatchObject({ id: FAULT, status: "running" });
    expect(now).toBe(Date.parse(at(2 + 2 / 60)));
  });

  it("is refused for another one, and when it has begun", async () => {
    const other = await start(0.5, "memory_leak");
    expect(other.status).toBe(409);
    expect(other.body).toMatchObject({
      detail: expect.stringContaining("one fault, the database outage") as string,
    });
    expect(other.now).toBe(T0 + 30_000);
    const again = await start(5, "db_outage");
    expect(again.status).toBe(409);
    expect(again.body).toMatchObject({
      detail: expect.stringContaining("begun already") as string,
    });
  });
});

describe("a question that a recording cannot answer", () => {
  it.each([
    ["/api/logs?q=timeout", 400], // the API searches words, which the pages do not ask for
    ["/api/incidents/unknown", 404],
    ["/api/chaos/faults/7", 404],
    ["/api/something-new", 404],
  ])("%s is refused as the API refuses", async (path, status) => {
    const refused = await watching().ask<Schemas["Problem"]>(path);
    expect(refused.status).toBe(status);
    expect(refused.body).toMatchObject({ type: "about:blank", status });
    expect(refused.body.detail).toMatch(/^This page plays back a recording/);
  });

  it("is refused for another method", async () => {
    expect((await watching().ask("/api/retrainings", {})).status).toBe(404);
  });
});
