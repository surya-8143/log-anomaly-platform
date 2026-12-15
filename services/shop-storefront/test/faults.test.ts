/** Fault hooks (ADR 0018): behind the token, silent, and failing the way a bug would. */
import {
  InMemorySpanExporter,
  SimpleSpanProcessor,
  TracerProvider,
} from "@opentelemetry/sdk-trace";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Faults, type FaultsOptions } from "../src/faults.ts";
import { logLine, startShop, type Shop } from "./helpers.ts";

const TOKEN = "test-token-0123456789abcdef"; // made up for these tests
const AUTHORIZED = { authorization: `Bearer ${TOKEN}` };
const ALL_OFF = {
  error_rate: 0,
  latency_ms: 0,
  leak_mb_per_s: 0,
  leaked_mb: 0,
  expires_at: null,
};

let shop: Shop | undefined;
afterEach(async () => {
  await shop?.close();
  shop = undefined;
});

/** The storefront with the fault hooks on. */
async function faultyShop(
  options: FaultsOptions = {},
  tracerProvider?: TracerProvider,
): Promise<{ s: Shop; faults: Faults }> {
  const faults = new Faults(options);
  shop = await startShop({
    config: { faultToken: TOKEN },
    faults,
    ...(tracerProvider === undefined ? {} : { tracerProvider }),
  });
  return { s: shop, faults };
}

/** Requests the shop logged (admin requests are not among them). */
function requestLines(s: Shop): Record<string, unknown>[] {
  return s.lines().filter((line) => "request_id" in line);
}

describe("the fault hooks", () => {
  it("do not exist without a token", async () => {
    shop = await startShop();

    const answer = await shop.http.get("/admin/faults").set(AUTHORIZED);

    expect(answer.status).toBe(404);
    expect(answer.body.error).toBe("not_found");
  });

  it.each([
    [undefined, "no_token"],
    [`Basic ${TOKEN}`, "no_token"],
    ["Bearer", "no_token"],
    ["Bearer wrong-token-0123456789", "wrong_token"],
    [`Bearer ${TOKEN.slice(0, 20)}`, "wrong_token"],
  ])("refuse the authorization %s (%s)", async (authorization, reason) => {
    const { s, faults } = await faultyShop();
    const headers: Record<string, string> = authorization === undefined ? {} : { authorization };

    const answer = await s.http.put("/admin/faults").set(headers).send({ error_rate: 1 });

    expect(answer.status).toBe(401);
    expect(answer.body.error).toBe("unauthorized");
    expect(answer.headers["www-authenticate"]).toBe('Bearer realm="shop-admin"');
    const line = await logLine(s.lines, { msg: "admin request refused" });
    expect(line).toMatchObject({ level: "warn", reason, path: "/admin/faults" });
    expect(faults.active().error_rate).toBe(0);
  });

  it("never log the token", async () => {
    const { s } = await faultyShop();

    await s.http.get("/admin/faults").set(AUTHORIZED);
    await s.http.get("/admin/faults").set({ authorization: `Bearer ${TOKEN}x` });
    await logLine(s.lines, { msg: "admin request refused" });

    expect(JSON.stringify(s.lines())).not.toContain(TOKEN);
  });

  it.each([
    '{"error_rate": 1.5}',
    '{"error_rate": -0.1}',
    '{"error_rate": "0.3"}', // a number as text
    '{"latency_ms": 60001}',
    '{"latency_ms": 1.5}',
    '{"leak_mb_per_s": 101}',
    '{"latency_ms": 10, "duration_s": 0}',
    '{"latency": 500}', // misspelt
    "[]",
    "{latency_ms",
    "",
  ])("check the settings %s", async (body) => {
    const { s } = await faultyShop();

    const answer = await s.http
      .put("/admin/faults")
      .set({ ...AUTHORIZED, "content-type": "application/json" })
      .send(body);

    expect(answer.status).toBe(400);
    expect(answer.body.error).toBe("invalid_request");
  });

  it("are silent: not logged, traced or counted", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = new TracerProvider({
      spanProcessors: [new SimpleSpanProcessor({ exporter })],
    });
    const { s } = await faultyShop({}, provider);

    await s.http.put("/admin/faults").set(AUTHORIZED).send({ latency_ms: 1 });
    await s.http.get("/admin/faults").set(AUTHORIZED);
    await s.http.get("/admin/unknown").set(AUTHORIZED).expect(404);
    await s.http.delete("/admin/faults").set(AUTHORIZED);
    await s.http.get("/healthz"); // a request that is logged, to wait for
    await logLine(s.lines, { msg: "request completed" });
    const metrics = await s.http.get("/metrics");

    expect(requestLines(s).map((line) => line["route"])).toEqual(["/healthz"]);
    expect(metrics.text).not.toContain("/admin");
    expect(exporter.getFinishedSpans().map((span) => span.name)).toEqual(["GET /healthz"]);
  });
});

describe("an error fault", () => {
  it("looks like a bug", async () => {
    const { s } = await faultyShop();
    await s.http.put("/admin/faults").set(AUTHORIZED).send({ error_rate: 1 }).expect(200);

    const answer = await s.http.get("/products/sku-1002");

    expect(answer.status).toBe(500);
    expect(answer.body.error).toBe("internal");
    const failed = await logLine(s.lines, { msg: "unexpected error" });
    expect(failed["err"]).toMatchObject({ message: "injected error (fault hook)" });
    const completed = await logLine(s.lines, { msg: "request completed", status_code: 500 });
    expect(completed).toMatchObject({ route: "/products/:productId", level: "error" });
    await s.http.get("/healthz").expect(200); // probes are not hit
  });

  it.each([
    [0.3, 0.29, 500],
    [0.3, 0.31, 200],
    [0, 0, 200], // off, even for the lowest draw
  ])("at rate %d with a draw of %d answers %d", async (errorRate, draw, status) => {
    const { s, faults } = await faultyShop({ draw: () => draw });
    faults.apply({ error_rate: errorRate, latency_ms: 0, leak_mb_per_s: 0 }, null);

    await s.http.get("/products").expect(status);
  });
});

describe("a latency fault", () => {
  it("slows the shop, not the probe", async () => {
    const { s } = await faultyShop();
    await s.http.put("/admin/faults").set(AUTHORIZED).send({ latency_ms: 200 });

    let started = performance.now();
    await s.http.get("/products").expect(200);
    const slow = performance.now() - started;
    started = performance.now();
    await s.http.get("/healthz").expect(200);
    const probe = performance.now() - started;

    expect(slow).toBeGreaterThanOrEqual(180);
    expect(probe).toBeLessThan(150);
  });
});

describe("faults", () => {
  it("switch off when their time is up", async () => {
    let now = new Date("2026-12-15T10:00:00.000Z");
    const { s, faults } = await faultyShop({ now: () => now });
    const settings = { error_rate: 1, leak_mb_per_s: 1, duration_s: 60 };
    const set = await s.http.put("/admin/faults").set(AUTHORIZED).send(settings);
    expect(set.body.expires_at).toBe("2026-12-15T10:01:00.000Z");
    faults.grow();

    now = new Date(now.getTime() + 60_000);

    const state = await s.http.get("/admin/faults").set(AUTHORIZED);
    expect(state.body).toEqual(ALL_OFF);
  });
});

describe("a leak", () => {
  it("grows up to the cap and is freed", async () => {
    const { s, faults } = await faultyShop({ leakCapMb: 5 });
    await s.http.put("/admin/faults").set(AUTHORIZED).send({ leak_mb_per_s: 2 });

    const leaked: number[] = [];
    for (let second = 0; second < 4; second++) {
      faults.grow(); // what the leak timer does every second
      const state = await s.http.get("/admin/faults").set(AUTHORIZED);
      leaked.push(state.body.leaked_mb as number);
    }
    const cleared = await s.http.delete("/admin/faults").set(AUTHORIZED);

    expect(leaked).toEqual([2, 4, 5, 5]);
    expect(cleared.body).toEqual(ALL_OFF);
  });
});

describe("a crash", () => {
  it("answers, then ends the process without a word", async () => {
    const exitProcess = vi.fn<(code: number) => void>();
    const { s } = await faultyShop({ exitProcess });

    const answer = await s.http.post("/admin/crash").set(AUTHORIZED);

    expect(answer.status).toBe(202);
    expect(answer.body).toEqual({ status: "crashing" });
    await vi.waitFor(() => expect(exitProcess).toHaveBeenCalledWith(1));
    expect(requestLines(s)).toEqual([]);
  });
});
