/**
 * platform-api's answers, from the recording (ADR 0111): what the API answered at the moment
 * that is played. The rows the pages filter are filtered here by the API's own rules (ADR
 * 0051, 0052); other answers are given as they were. A question the recording cannot answer
 * is refused with a problem (RFC 9457), as the API refuses, never answered wrongly.
 */
import type { Player } from "./player";
import {
  micros,
  type At,
  type Line,
  type Recording,
  type Schemas,
  type TableName,
  type Tables,
} from "./recording";

export const RECORDED = "This page plays back a recording";

/** The longest span whose minutes are all recorded; a longer one is recorded as a whole. */
export const MINUTES_MS = 6 * 3_600_000;

const DEMO: Schemas["SignedIn"] = {
  access_token: "recording", // nobody checks it: there is no server
  token_type: "bearer",
  expires_in: 86_400,
  user: { username: "demo", role: "viewer" },
};

const TITLES: Record<number, string> = {
  400: "Bad Request",
  401: "Unauthorized",
  403: "Forbidden",
  404: "Not Found",
  409: "Conflict",
};

class Refusal extends Error {
  readonly status: number;
  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
  }
}

type Row = Record<string, unknown>;
interface Asked {
  id: string; // what the path names, or ""
  query: URLSearchParams;
  body: Row;
}
interface Route {
  method: "GET" | "POST";
  path: RegExp;
  takes?: readonly string[]; // the query's names it knows
  status?: number;
  answer: (asked: Asked) => object | null;
}

export class Answers {
  readonly #recording: Recording;
  readonly #player: Player;
  readonly #routes: Route[];
  #signedIn = true; // a visitor lands signed in as the demo

  constructor(recording: Recording, player: Player) {
    this.#recording = recording;
    this.#player = player;
    this.#routes = this.#make();
  }

  /** The API's answer to this request. */
  async to(request: Request): Promise<Response> {
    const { pathname, searchParams: query } = new URL(request.url);
    try {
      for (const route of this.#routes) {
        const match = route.path.exec(pathname);
        if (match === null || route.method !== request.method) continue;
        for (const name of query.keys()) {
          if (route.takes?.includes(name) !== true)
            throw new Refusal(400, `${RECORDED}, which cannot be asked for "${name}".`);
        }
        const body = route.method === "POST" ? await bodyOf(request) : {};
        const answer = route.answer({ id: decodeURIComponent(match[1] ?? ""), query, body });
        return answer === null
          ? new Response(null, { status: 204 })
          : Response.json(answer, { status: route.status ?? 200 });
      }
      throw new Refusal(404, `${RECORDED}, which has no ${pathname}.`);
    } catch (error) {
      if (!(error instanceof Refusal)) throw error;
      const { status, message: detail } = error;
      const title = TITLES[status] ?? "Error";
      return Response.json(
        { type: "about:blank", title, status, detail, errors: null } satisfies Schemas["Problem"],
        { status, headers: { "Content-Type": "application/problem+json" } },
      );
    }
  }

  #make(): Route[] {
    const list = { method: "GET" } as const;
    return [
      { method: "POST", path: /^\/api\/auth\/refresh$/, answer: () => this.#refresh() },
      { method: "POST", path: /^\/api\/auth\/demo$/, answer: () => this.#signIn() },
      {
        method: "POST",
        path: /^\/api\/auth\/login$/,
        answer: () => {
          throw new Refusal(403, `${RECORDED}: there is no server to sign in to. Take the demo.`);
        },
      },
      { method: "POST", path: /^\/api\/auth\/logout$/, answer: () => this.#signOut() },
      { ...list, path: /^\/api\/health$/, answer: () => this.#whole("health") },
      {
        ...list,
        path: /^\/api\/scores$/,
        takes: ["since", "until"],
        answer: ({ query }) => this.#scores(query),
      },
      {
        ...list,
        path: /^\/api\/logs$/,
        takes: ["service", "severity", "trace_id", "since", "until", "order", "cursor", "limit"],
        answer: ({ query }) => this.#logs(query),
      },
      {
        ...list,
        path: /^\/api\/templates$/,
        takes: ["since", "until", "cursor", "limit"],
        answer: ({ query }) => this.#paged(`templates${spanOf(query)}`, query),
      },
      {
        ...list,
        path: /^\/api\/anomalies$/,
        takes: ["service", "kind", "since", "until", "cursor", "limit"],
        answer: ({ query }) => this.#anomalies(query),
      },
      {
        ...list,
        path: /^\/api\/incidents$/,
        takes: ["status", "severity", "service", "since", "until", "cursor", "limit"],
        answer: ({ query }) => this.#incidents(query),
      },
      {
        ...list,
        path: /^\/api\/incidents\/([^/]+)$/,
        answer: ({ id }) => this.#one("incident", (row) => row.incident_id, id),
      },
      { ...list, path: /^\/api\/models$/, answer: () => this.#whole("models") },
      {
        ...list,
        path: /^\/api\/model-events$/,
        takes: ["cursor", "limit"],
        answer: ({ query }) => this.#paged("model-events", query),
      },
      {
        ...list,
        path: /^\/api\/retrainings$/,
        takes: ["cursor", "limit"],
        answer: ({ query }) => this.#paged("retrainings", query),
      },
      {
        ...list,
        path: /^\/api\/drift\/scores$/,
        // The bins were cut at UTC's hours: the reader's offset cannot move them any more.
        takes: ["since", "until", "offset_min"],
        answer: ({ query }) => this.#whole(`drift${spanOf(query)}`),
      },
      { ...list, path: /^\/api\/chaos\/scenarios$/, answer: () => this.#whole("scenarios") },
      {
        ...list,
        path: /^\/api\/chaos\/faults$/,
        takes: ["cursor", "limit"],
        answer: ({ query }) => page(this.#faults(), query),
      },
      {
        method: "POST",
        path: /^\/api\/chaos\/faults$/,
        status: 201,
        answer: ({ body }) => this.#start(body["scenario"]),
      },
      {
        ...list,
        path: /^\/api\/chaos\/faults\/(\d+)$/,
        answer: ({ id }) => ({
          ...this.#one("fault", (row) => row.id, Number(id)),
          // The page counts a fault's seconds by the API's clock, and here that is the player's.
          checked_at: new Date(this.#player.now()).toISOString(),
        }),
      },
    ];
  }

  // ---------------------------------------------------------------- signing in
  #refresh(): object {
    if (!this.#signedIn) throw new Refusal(401, "Not signed in.");
    return DEMO;
  }

  #signIn(): object {
    this.#signedIn = true;
    return DEMO;
  }

  #signOut(): null {
    this.#signedIn = false;
    return null;
  }

  // ---------------------------------------------------------------- what was seen by now
  /** What had been seen by the moment that is played. */
  #seen<T>(rows: readonly At<T>[]): T[] {
    const now = this.#player.now();
    return rows.filter(([at]) => Date.parse(at) <= now).map(([, row]) => row);
  }

  /** Each row as it was at the moment that is played. */
  #rows<Name extends TableName>(name: Name, key: (row: Tables[Name]) => unknown): Tables[Name][] {
    const rows = this.#seen(this.#recording.tables[name] as At<Tables[Name]>[]);
    return [...new Map(rows.map((row) => [key(row), row])).values()];
  }

  #one<Name extends TableName>(
    name: Name,
    key: (row: Tables[Name]) => unknown,
    id: unknown,
  ): Tables[Name] {
    const found = this.#rows(name, key).find((row) => key(row) === id);
    if (found === undefined) throw new Refusal(404, `${RECORDED}, which has no ${name} ${id}.`);
    return found;
  }

  #whole(question: string): object {
    const given = this.#recording.answers[question] ?? [];
    const answer = this.#seen(given).at(-1);
    if (answer === undefined) throw new Refusal(404, `${RECORDED}, which does not have this.`);
    return answer;
  }

  #paged(question: string, query: URLSearchParams): object {
    const answer = this.#whole(question) as { items: object[] };
    return { ...answer, ...page(answer.items, query) };
  }

  // ---------------------------------------------------------------- the questions
  #scores(query: URLSearchParams): object {
    const [since, until] = [query.get("since"), query.get("until")];
    if (since === null || until === null || Date.parse(until) - Date.parse(since) > MINUTES_MS)
      return this.#whole(`scores${spanOf(query)}`);
    const items = this.#rows("scores", (bin) => `${bin.start_at} ${bin.service}`)
      .filter((bin) => within(bin.start_at, query))
      .sort((a, b) => order(a.start_at, b.start_at) || order(a.service, b.service));
    return { since, until, step_s: 60, items } satisfies Schemas["Scores"];
  }

  #logs(query: URLSearchParams): object {
    const oldest = query.get("order") === "oldest" ? 1 : -1;
    const severities = query.getAll("severity");
    const lines = this.#seen(this.#recording.lines)
      .filter(
        (line) =>
          is(line.service, query.get("service")) &&
          is(line.trace_id, query.get("trace_id")) &&
          (severities.length === 0 || severities.includes(line.severity ?? "")) &&
          within(line.time, query),
      )
      .sort((a, b) => oldest * (order(a.time, b.time) || order(a.event_id, b.event_id)))
      .map(asTheApi);
    return page(lines, query) satisfies Schemas["LogPage"];
  }

  #anomalies(query: URLSearchParams): object {
    const items = this.#rows("anomalies", (row) => row.anomaly_id)
      .filter(
        (row) =>
          has(row.services, query.get("service")) &&
          is(row.kind, query.get("kind")) &&
          within(row.start_at, query),
      )
      .sort((a, b) => order(b.start_at, a.start_at) || order(b.anomaly_id, a.anomaly_id));
    return page(items, query) satisfies Schemas["AnomalyPage"];
  }

  #incidents(query: URLSearchParams): object {
    const items = this.#rows("incidents", (row) => row.incident_id)
      .filter(
        (row) =>
          is(row.status, query.get("status")) &&
          is(row.severity, query.get("severity")) &&
          has(row.services, query.get("service")) &&
          within(row.started_at, query),
      )
      .sort((a, b) => order(b.started_at, a.started_at) || order(b.incident_id, a.incident_id));
    return page(items, query) satisfies Schemas["IncidentPage"];
  }

  #faults(): Schemas["Fault"][] {
    return this.#rows("faults", (row) => row.id).sort((a, b) => b.id - a.id);
  }

  /** The Chaos Lab's button: goes to the moment when the recorded fault was started. */
  #start(scenario: unknown): object {
    const recorded = this.#recording.tables.faults.find(
      ([, fault]) => fault.id === this.#recording.fault,
    );
    if (recorded === undefined) throw new Refusal(409, `${RECORDED} without a fault.`);
    const [at, fault] = recorded;
    if (scenario !== fault.scenario)
      throw new Refusal(
        409,
        `${RECORDED} of one fault, the database outage. On the real platform this button starts any of them.`,
      );
    if (Date.parse(at) <= this.#player.now())
      throw new Refusal(409, `${RECORDED}, and its outage has begun already. Play it again below.`);
    this.#player.jump(Date.parse(at));
    return fault;
  }
}

// ------------------------------------------------------------------ the API's rules
/** A line without what only the live feed sends: its template's text and its stream. */
function asTheApi(line: Line): Schemas["LogLine"] {
  const { time, event_id, service, severity, template_id, message, attributes } = line;
  const { trace_id, span_id } = line;
  return { time, event_id, service, severity, template_id, message, attributes, trace_id, span_id };
}

function is(value: unknown, asked: string | null): boolean {
  return asked === null || value === asked;
}

function has(values: readonly string[], asked: string | null): boolean {
  return asked === null || values.includes(asked);
}

/** Whether a time is in the span asked for: from `since` until before `until`. */
function within(time: string, query: URLSearchParams): boolean {
  const [since, until] = [query.get("since"), query.get("until")];
  const at = instant(time);
  return (since === null || at >= instant(since)) && (until === null || at < instant(until));
}

function instant(time: string): number {
  return micros(time) ?? Date.parse(time) * 1_000;
}

/** Times by their moment, other texts by their letters. */
function order(a: string, b: string): number {
  const [x, y] = [micros(a) ?? a, micros(b) ?? b];
  return x < y ? -1 : x > y ? 1 : 0;
}

/** How long the span asked for is, as the recording names it: " 3600000", or "" for none. */
function spanOf(query: URLSearchParams): string {
  const [since, until] = [query.get("since"), query.get("until")];
  return since === null || until === null ? "" : ` ${Date.parse(until) - Date.parse(since)}`;
}

/** A page of the rows. The API's cursors are for the API alone to read; here, a place. */
function page<T>(rows: readonly T[], query: URLSearchParams): { items: T[]; next: string | null } {
  const from = Number(query.get("cursor") ?? 0);
  const to = from + Number(query.get("limit") ?? 50);
  return { items: rows.slice(from, to), next: to < rows.length ? String(to) : null };
}

async function bodyOf(request: Request): Promise<Row> {
  const text = await request.text();
  return text === "" ? {} : (JSON.parse(text) as Row);
}
