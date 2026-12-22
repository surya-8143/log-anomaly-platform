// The session's middleware against a fake API: the access token on every request, one
// refresh when it has expired, and signed out only when the API says so (ADR 0063).
import { describe, expect, it } from "vitest";
import { ApiError, answer, createApi } from "./client";
import type { SignedIn } from "./session";

const ORIGIN = "http://dashboard.test";
const ADMIN = { username: "admin", role: "admin" } as const;

/** platform-api as far as signing in goes: tokens it took, and the refresh cookie. */
class FakeApi {
  good = new Set<string>(); // access tokens the API takes
  cookie: "good" | "refused" | "unreachable" = "good";
  refreshes = 0;
  seen: { path: string; authorization: string | null; body: string }[] = [];
  #issued = 0;
  readonly #held = new Map<string, Promise<void>>();

  /** The next request to `path` waits for `until` before it is answered. */
  hold(path: string, until: Promise<void>): void {
    this.#held.set(path, until);
  }

  readonly fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const request = input instanceof Request ? input : new Request(input, init);
    const path = new URL(request.url).pathname;
    const authorization = request.headers.get("Authorization");
    this.seen.push({ path, authorization, body: await request.text() });
    if (path === "/api/auth/refresh") return this.#refresh();
    if (path === "/api/auth/login") return problem(401, "wrong username or password");
    const held = this.#held.get(path);
    this.#held.delete(path);
    if (held !== undefined) await held;
    if (authorization === null || !this.good.has(authorization.replace("Bearer ", ""))) {
      return problem(401, "not signed in");
    }
    if (path === "/api/incidents/missing") return problem(404, "no such incident");
    return json(200, { path });
  };

  signIn(): SignedIn {
    const token = `token-${++this.#issued}`;
    this.good.add(token);
    return { access_token: token, token_type: "bearer", expires_in: 900, user: ADMIN };
  }

  #refresh(): Response {
    this.refreshes += 1;
    if (this.cookie === "refused") return problem(401, "signed out");
    if (this.cookie === "unreachable") return problem(503, "the API cannot answer now");
    return json(200, this.signIn());
  }
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function problem(status: number, detail: string): Response {
  const body = { type: "about:blank", title: "Refused", status, detail };
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/problem+json" },
  });
}

function setUp() {
  const fake = new FakeApi();
  const { api, session } = createApi(ORIGIN, fake.fetch);
  return { fake, api, session };
}

/** A signed-in session whose access token the API no longer takes, as 15 minutes later. */
function expired() {
  const { fake, api, session } = setUp();
  session.signedIn({ ...fake.signIn(), access_token: "expired" });
  return { fake, api, session };
}

describe("the session", () => {
  it("sends the access token with every request", async () => {
    const { fake, api, session } = setUp();
    const signedIn = fake.signIn();
    session.signedIn(signedIn);

    const { data } = await api.GET("/api/auth/me");

    expect(data).toEqual({ path: "/api/auth/me" });
    expect(fake.seen.map((request) => request.authorization)).toEqual([
      `Bearer ${signedIn.access_token}`,
    ]);
    expect(session.user()).toEqual(ADMIN);
  });

  it("refreshes an expired token once and sends the request again", async () => {
    const { fake, api, session } = expired();

    const { data } = await api.GET("/api/health");

    expect(data).toEqual({ path: "/api/health" });
    expect(fake.refreshes).toBe(1);
    expect(fake.seen.map((request) => request.path)).toEqual([
      "/api/health",
      "/api/auth/refresh",
      "/api/health",
    ]);
    expect(fake.seen.at(-1)?.authorization).toBe(`Bearer ${session.token()}`);
  });

  it("refreshes once for requests refused at the same time", async () => {
    const { fake, api } = expired();

    const answers = await Promise.all([
      api.GET("/api/health"),
      api.GET("/api/templates"),
      api.GET("/api/incidents"),
    ]);

    expect(answers.map((each) => each.response.status)).toEqual([200, 200, 200]);
    expect(fake.refreshes).toBe(1);
  });

  it("does not refresh again for a request refused before another refreshed", async () => {
    const { fake, api } = expired();
    let answerFirst = () => {};
    fake.hold("/api/health", new Promise((resolve) => (answerFirst = resolve)));

    const first = api.GET("/api/health"); // held: its 401 comes after the refresh below
    const second = await api.GET("/api/templates"); // 401, refresh, sent again
    answerFirst();

    expect(second.response.status).toBe(200);
    expect((await first).response.status).toBe(200);
    expect(fake.refreshes).toBe(1);
  });

  it("sends a request with a body again whole", async () => {
    const { fake, api } = expired();

    await api.POST("/api/chaos/faults", { body: { scenario: "db_outage" } });

    const sent = fake.seen.filter((request) => request.path === "/api/chaos/faults");
    expect(sent.map((request) => JSON.parse(request.body))).toEqual([
      { scenario: "db_outage" },
      { scenario: "db_outage" },
    ]);
  });

  it("signs out when the API refuses the refresh, and the 401 stands", async () => {
    const { fake, api, session } = expired();
    fake.cookie = "refused";
    const changes: (string | null)[] = [];
    session.subscribe(() => changes.push(session.user()?.username ?? null));

    const { response, error } = await api.GET("/api/health");

    expect(response.status).toBe(401);
    expect(error).toMatchObject({ detail: "not signed in" });
    expect(session.user()).toBeNull();
    expect(session.token()).toBeNull();
    expect(changes).toEqual([null]);
  });

  it("forgets nothing when the refresh cannot be answered", async () => {
    const { fake, api, session } = expired();
    fake.cookie = "unreachable";

    const { response } = await api.GET("/api/health");

    expect(response.status).toBe(401);
    expect(session.user()).toEqual(ADMIN);
    expect(session.token()).toBe("expired");
  });

  it("never refreshes for a wrong password", async () => {
    const { fake, api } = setUp();

    const { response } = await api.POST("/api/auth/login", {
      body: { username: "admin", password: "wrong" },
    });

    expect(response.status).toBe(401);
    expect(fake.refreshes).toBe(0);
  });

  it("finds out on a page load whether the refresh cookie still signs in", async () => {
    const { fake, session } = setUp();
    const changes: (string | null)[] = [];
    const stop = session.subscribe(() => changes.push(session.user()?.username ?? null));

    expect(await session.refresh()).toBe(true);
    fake.cookie = "refused";
    stop();
    expect(await session.refresh()).toBe(false);

    expect(changes).toEqual(["admin"]); // nothing after it stopped listening
    expect(session.user()).toBeNull();
  });
});

describe("answer", () => {
  it("gives the data of an answer the API took", async () => {
    const { fake, api, session } = setUp();
    session.signedIn(fake.signIn());

    expect(await answer(api.GET("/api/health"))).toEqual({ path: "/api/health" });
  });

  it("throws the problem the API answered", async () => {
    const { fake, api, session } = setUp();
    session.signedIn(fake.signIn());

    const refused = answer(
      api.GET("/api/incidents/{incident_id}", { params: { path: { incident_id: "missing" } } }),
    );

    await expect(refused).rejects.toBeInstanceOf(ApiError);
    await expect(refused).rejects.toMatchObject({
      status: 404,
      message: "no such incident",
      problem: { status: 404, detail: "no such incident" },
    });
  });
});
