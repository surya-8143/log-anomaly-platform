/**
 * Records the running platform for the page that plays it back (ADR 0111):
 *
 *   node replay/record.ts                 a database outage, about ten minutes
 *   node replay/record.ts --try 60        a minute without a fault, to try it out
 *
 * It signs in as the demo, as any visitor may, and only does what the demo may: it reads what
 * the pages read, listens to the live feed, and starts one `db_outage`, a real fault in the
 * shop, which opens a real incident (and tells Discord, if the platform does). Everything is
 * kept with the moment it was seen. The file is written only if it is complete and holds
 * nothing private.
 */
import { writeFileSync } from "node:fs";
import { parseArgs } from "node:util";
import type { components } from "../src/api/schema";
import {
  toFile,
  written,
  type At,
  type Line,
  type Recording,
  type TableName,
  type Tables,
} from "../src/replay/recording.ts";
import { inRows, privateIn, rounded, traceIds } from "../src/replay/checks.ts";

type Schemas = components["schemas"];

const { values: options } = parseArgs({
  options: {
    api: { type: "string", default: "http://127.0.0.1:8150" },
    out: { type: "string", default: "replay/recording.json" },
    before: { type: "string", default: "75" }, // seconds played before the outage
    after: { type: "string", default: "40" }, // and after its incident has closed
    try: { type: "string" }, // seconds without a fault
  },
});

const trial = options.try === undefined ? null : Number(options.try) * 1_000;
const SCENARIO = "db_outage";
const WARM_UP_S = 60; // lines from before the first moment that is played
const QUICK_MS = 2_500; // health, incidents, faults and anomalies are read this often
const SLOW_MS = 60_000; // what changes little
const DETAIL_MS = 60_000; // an open incident's page, if nothing has joined it before
const LONGEST_MS = 20 * 60_000; // an incident that has not closed by then: something is wrong
const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const INCIDENTS = 20;
const FAULTS = 10; // what the Chaos Lab lists

const sleep = (ms: number) => new Promise((done) => setTimeout(done, ms));
const iso = (ms: number) => written(ms * 1_000);
const say = (text: string) => console.log(`${new Date().toISOString().slice(11, 19)} ${text}`);

// ------------------------------------------------------------------ the API, as the demo
let token = "";
let signedInAt = -Infinity;

async function call<T>(path: string, body?: object): Promise<T> {
  if (performance.now() - signedInAt > 10 * 60_000) {
    signedInAt = performance.now();
    const answer = await fetch(`${options.api}/api/auth/demo`, { method: "POST" });
    if (!answer.ok) throw new Error(`signing in as the demo: ${answer.status}`);
    token = ((await answer.json()) as Schemas["SignedIn"]).access_token;
  }
  for (;;) {
    const answer = await fetch(`${options.api}${path}`, {
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    if (answer.status === 429 && body === undefined) {
      await sleep(5_000); // too many questions in this minute
      continue;
    }
    if (!answer.ok) throw new Error(`${path}: ${answer.status} ${await answer.text()}`);
    return (await answer.json()) as T;
  }
}

/** Every page of a list. */
async function all<T>(path: string): Promise<T[]> {
  const items: T[] = [];
  let cursor = "";
  do {
    const page = await call<{ items: T[]; next: string | null }>(path + cursor);
    items.push(...page.items);
    cursor = page.next === null ? "" : `&cursor=${encodeURIComponent(page.next)}`;
  } while (cursor !== "");
  return items;
}

const span = (end: number, ms: number) => `since=${iso(end - ms)}&until=${iso(end)}`;

// ------------------------------------------------------------------ what is kept
const recording: Recording = {
  start: "",
  end: "",
  fault: 0,
  tables: { scores: [], anomalies: [], incidents: [], incident: [], faults: [], fault: [] },
  answers: {},
  lines: [],
};
let startMs = 0; // the first moment that is played, once there is one
const last = new Map<string, string>();

/**
 * What one look at the platform found. It is dated once the look is over, all with one moment:
 * asked one after the other, a list would show an incident some milliseconds before its page.
 */
let found: [at: string, value: unknown][] = [];

/** Dates it: now, or before the first moment played, and then it is what that moment finds. */
function date(): void {
  const at = iso(startMs === 0 ? 0 : Date.now());
  for (const row of found) row[0] = at;
  found = [];
}

/** Whether this is new, or has changed since it was last seen. */
function changed(what: string, value: object): boolean {
  const text = JSON.stringify({ ...value, checked_at: null }); // when it was asked: no change
  if (last.get(what) === text) return false;
  last.set(what, text);
  return true;
}

/** Keeps the row if it is news, and says whether it is. */
function keep<Name extends TableName>(name: Name, id: unknown, row: Tables[Name]): boolean {
  const news = changed(`${name} ${id}`, row);
  if (news) {
    const dated: [string, Tables[Name]] = ["", row];
    (recording.tables[name] as At<Tables[Name]>[]).push(dated);
    found.push(dated);
  }
  return news;
}

function keepAnswer(question: string, answer: object): void {
  if (!changed(question, answer)) return;
  const dated: [string, object] = ["", answer];
  (recording.answers[question] ??= []).push(dated);
  found.push(dated);
}

// ------------------------------------------------------------------ the live feed
const seen = new Set<string>();
let lost = 0;

function keepLine(at: string, line: Line): void {
  if (seen.has(line.event_id)) return;
  seen.add(line.event_id);
  recording.lines.push([at, line]);
}

function listen(): Promise<WebSocket> {
  const socket = new WebSocket(`${options.api.replace(/^http/, "ws")}/api/ws/live`);
  return new Promise((ready, failed) => {
    socket.onopen = () => socket.send(JSON.stringify({ type: "auth", token }));
    socket.onclose = ({ code }) => {
      if (code !== 1000) lost += 1;
      failed(new Error(`the live feed closed: ${code}`));
    };
    socket.onmessage = ({ data }) => {
      const message = JSON.parse(String(data)) as { type: string; data: Line; count: number };
      if (message.type === "ready")
        socket.send(JSON.stringify({ type: "subscribe", channels: { logs: {} } }));
      if (message.type === "subscribed") ready(socket);
      if (message.type === "log") keepLine(iso(Date.now()), message.data);
      if (message.type === "missed") lost += message.count;
    };
  });
}

/** A new token for the feed, before the old one ends: after 15 minutes it would close. */
async function renew(socket: WebSocket): Promise<void> {
  await call("/api/health");
  socket.send(JSON.stringify({ type: "auth", token }));
}

// ------------------------------------------------------------------ what the pages ask
let minuteEnd = 0;
let detailAt = -Infinity;

async function quick(details = true): Promise<Schemas["Incident"][]> {
  const health = await call<Schemas["Health"]>("/api/health");
  keepAnswer("health", health);
  keepAnswer("scenarios", await call("/api/chaos/scenarios"));

  const { items: faults } = await call<Schemas["FaultPage"]>(`/api/chaos/faults?limit=${FAULTS}`);
  for (const fault of faults) keep("faults", fault.id, fault);
  if (recording.fault !== 0) {
    const fault = await call<Schemas["FaultDetail"]>(`/api/chaos/faults/${recording.fault}`);
    keep("fault", fault.id, fault);
  }

  const { items: incidents } = await call<Schemas["IncidentPage"]>(
    `/api/incidents?limit=${INCIDENTS}`,
  );
  for (const incident of incidents) {
    const news = keep("incidents", incident.incident_id, incident);
    const due = incident.status === "open" && performance.now() - detailAt > DETAIL_MS;
    if (!details || !(news || due)) continue;
    detailAt = performance.now();
    await incidentDetail(incident.incident_id);
  }

  const recent = startMs === 0 ? Date.now() : startMs;
  const { items: anomalies } = await call<Schemas["AnomalyPage"]>(
    `/api/anomalies?limit=200&since=${iso(recent - 10 * 60_000)}`,
  );
  for (const anomaly of anomalies) keep("anomalies", anomaly.anomaly_id, anomaly);

  const end = Date.parse(health.minute?.end_at ?? "");
  if (end > minuteEnd) {
    // The first time six hours of minutes, for the pages' "1 hour" and "6 hours"; then the new.
    const length = minuteEnd === 0 ? 6 * HOUR : end - minuteEnd;
    const scores = await call<Schemas["Scores"]>(`/api/scores?${span(end, length)}`);
    for (const bin of scores.items) keep("scores", `${bin.start_at} ${bin.service}`, rounded(bin));
    minuteEnd = end;
  }
  return incidents;
}

async function incidentDetail(id: string): Promise<Schemas["IncidentDetail"]> {
  const detail = await call<Schemas["IncidentDetail"]>(`/api/incidents/${id}`);
  keep("incident", id, detail);
  return detail;
}

async function slow(): Promise<void> {
  const templates = await call<Schemas["TemplatePage"]>("/api/templates?limit=200");
  keepAnswer("templates", templates);
  const end = Date.parse(templates.until);
  for (const ms of [HOUR, 7 * DAY])
    keepAnswer(`templates ${ms}`, await call(`/api/templates?limit=200&${span(end, ms)}`));
  keepAnswer("models", await call("/api/models"));
  keepAnswer("model-events", await call("/api/model-events?limit=50"));
  try {
    keepAnswer("retrainings", await call("/api/retrainings?limit=50"));
  } catch (error) {
    if (trial === null) throw error;
    say("left out: the retrainings, which this platform is too old to have");
  }
}

/** The long charts: hundreds of bins, whose newest minutes are a hair's breadth. */
async function long(): Promise<void> {
  for (const ms of [DAY, 7 * DAY]) {
    const scores = await call<Schemas["Scores"]>(`/api/scores?${span(minuteEnd, ms)}`);
    keepAnswer(`scores ${ms}`, { ...scores, items: scores.items.map(rounded) });
  }
}

/** What happened before: the incidents and faults the pages list, and their traces' lines. */
async function past(incidents: readonly Schemas["Incident"][]): Promise<void> {
  const traces = new Set<string>();
  for (const { incident_id } of incidents)
    for (const id of traceIds(await incidentDetail(incident_id))) traces.add(id);
  for (const id of traces)
    for (const line of await all<Schemas["LogLine"]>(
      `/api/logs?limit=200&order=oldest&trace_id=${id}`,
    ))
      keepLine(line.time, { ...line, template: null, stream: null });

  for (const [, { id }] of recording.tables.faults) {
    const fault = await call<Schemas["FaultDetail"]>(`/api/chaos/faults/${id}`);
    keep("fault", id, fault);
    if (fault.started_at === null || fault.until === null) continue;
    const [since, until] = [Date.parse(fault.started_at) - 60_000, Date.parse(fault.until)];
    const { items } = await call<Schemas["AnomalyPage"]>(
      `/api/anomalies?limit=200&since=${iso(since)}&until=${iso(until + 180_000)}`,
    );
    for (const anomaly of items) keep("anomalies", anomaly.anomaly_id, anomaly);
  }
  const drift = await call<Schemas["ScoreDrift"]>("/api/drift/scores");
  keepAnswer("drift", drift);
  for (const ms of [DAY, 30 * DAY, 90 * DAY])
    keepAnswer(`drift ${ms}`, await call(`/api/drift/scores?${span(Date.parse(drift.until), ms)}`));
}

// ------------------------------------------------------------------ the recording
const scenarios = await call<Schemas["Scenarios"]>("/api/chaos/scenarios");
const now = await call<Schemas["Health"]>("/api/health");
if (trial === null && now.open_incident !== null)
  throw new Error("an incident is open: the outage would join it; try again once it has closed");
if (trial === null && scenarios.next_start_at !== null)
  throw new Error(`the demo may start its next fault at ${scenarios.next_start_at}`);

const socket = await listen();
const listening = Date.now();
say("listening; reading what the pages show");
const before = await quick(false);
await slow();
await long();
await past(before);
date();
if (trial === null) await sleep(listening + WARM_UP_S * 1_000 - Date.now());

startMs = Date.now();
recording.start = iso(startMs);
say("recording");
if (trial !== null) recording.fault = recording.tables.faults[0]?.[1].id ?? 0;

let slowAt = performance.now();
let renewAt = performance.now();
let closedAt: number | null = null;
for (;;) {
  const round = performance.now();
  if (
    trial === null &&
    recording.fault === 0 &&
    Date.now() - startMs > Number(options.before) * 1_000
  ) {
    const fault = await call<Schemas["Fault"]>("/api/chaos/faults", { scenario: SCENARIO });
    recording.fault = fault.id;
    say(`fault ${fault.id}, ${SCENARIO}, for ${fault.duration_s} s`);
  }
  const incidents = await quick();
  const opened = incidents.find((row) => Date.parse(row.opened_at) > startMs);
  if (changed("said", { status: opened?.status ?? "none" }) && opened !== undefined)
    say(`incident ${opened.incident_id}: ${opened.status}, ${opened.severity}`);
  if (closedAt === null && opened?.status === "resolved" && recording.fault !== 0) {
    closedAt = Date.now();
    await long();
    await slow();
  }
  if (performance.now() - slowAt > SLOW_MS) {
    slowAt = performance.now();
    await slow();
  }
  if (performance.now() - renewAt > 5 * 60_000) {
    renewAt = performance.now();
    await renew(socket);
  }
  date();
  const length = Date.now() - startMs;
  if (
    trial !== null
      ? length > trial
      : closedAt !== null && Date.now() - closedAt > Number(options.after) * 1_000
  )
    break;
  if (length > LONGEST_MS) throw new Error("no incident has opened and closed in 20 minutes");
  await sleep(Math.max(0, QUICK_MS - (performance.now() - round)));
}
const endMs = Date.now();
recording.end = iso(endMs);
await sleep(5_000); // the last lines are on their way
socket.close(1000);

// ------------------------------------------------------------------ is it complete, and fit to publish?
const stored = await all<Schemas["LogLine"]>(
  `/api/logs?limit=200&order=oldest&since=${iso(listening + 5_000)}&until=${iso(endMs - 5_000)}`,
);
const missing = stored.filter((line) => !seen.has(line.event_id));
if (lost > 0 || missing.length > 0)
  throw new Error(`not complete: the feed left out ${missing.length} of ${stored.length} lines`);

const zero = iso(0);
const from = <T>(rows: At<T>[]): At<T>[] =>
  rows.map(([at, value]) => [at === zero ? recording.start : at, value]);
for (const name of Object.keys(recording.tables) as TableName[])
  (recording.tables[name] as At<object>[]) = from(recording.tables[name] as At<object>[]);
for (const [question, given] of Object.entries(recording.answers))
  recording.answers[question] = from(given);
recording.lines = recording.lines.filter(([at]) => Date.parse(at) <= endMs);

const file = toFile(recording);
const secrets = privateIn(JSON.stringify(file));
if (secrets.length > 0) throw new Error(`not written: it holds ${secrets.join(", ")}`);

writeFileSync(options.out, inRows(file));
const kb = (value: unknown) => `${Math.round(JSON.stringify(value).length / 1_024)} KB`;
say(
  `${options.out}: ${kb(file)}, ${Math.round((endMs - startMs) / 1_000)} s, ${recording.lines.length} lines (${kb(file.lines)})`,
);
for (const [name, groups] of Object.entries(file.tables)) say(`  ${name}: ${kb(groups)}`);
for (const [name, given] of Object.entries(file.answers))
  say(`  ${name}: ${kb(given)}, ${given.length} times`);
