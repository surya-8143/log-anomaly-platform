/**
 * Fault hooks (ADR 0018): an admin API that makes this service misbehave on purpose, so
 * the chaos controller (task 5.1) can check that the detector notices.
 *
 *   GET    /admin/faults   the faults in force
 *   PUT    /admin/faults   {"error_rate", "latency_ms", "leak_mb_per_s", "duration_s"}
 *   DELETE /admin/faults   all off; leaked memory is freed
 *   POST   /admin/crash    answers 202, then the process exits at once
 *
 * The routes exist only when FAULT_TOKEN is set, and need "Authorization: Bearer <token>".
 * They are silent: not logged, traced or counted. A fault shows only through its
 * symptoms, as a real one would; the chaos controller records when it was on. Only a
 * refused request is logged, as a security warning.
 */
import { createHash, timingSafeEqual } from "node:crypto";
import { setTimeout as sleep } from "node:timers/promises";

import type { FastifyInstance, FastifyRequest } from "fastify";

/** The leak stops there: a run on the laptop cannot eat all its memory. In a container,
 * the memory limit (task 3.7) is reached first. */
export const LEAK_CAP_MB = 512;
/** Time to send the 202 before the process ends. */
const CRASH_DELAY_MS = 100;
const MEGABYTE = 1 << 20;

/** What an error fault fails with. It goes the same way as a bug. */
export class InjectedError extends Error {
  override name = "InjectedError";
  constructor() {
    super("injected error (fault hook)");
  }
}

/** The faults to switch on. Zero switches one off. */
export interface FaultSettings {
  /** Share of requests that fail with a 500. */
  readonly error_rate: number;
  /** Added before each request is handled. */
  readonly latency_ms: number;
  /** Memory kept and never used, every second. */
  readonly leak_mb_per_s: number;
}

/** The answer of every /admin/faults request. */
export interface FaultState extends FaultSettings {
  readonly leaked_mb: number;
  /** null: on until switched off. */
  readonly expires_at: string | null;
}

const OFF: FaultSettings = { error_rate: 0, latency_ms: 0, leak_mb_per_s: 0 };

/** Each field: its rule, and the message when a value breaks it. */
const RULES = {
  error_rate: { whole: false, min: 0, max: 1, says: "a number from 0 to 1" },
  latency_ms: { whole: true, min: 0, max: 60_000, says: "a whole number from 0 to 60000" },
  leak_mb_per_s: { whole: true, min: 0, max: 100, says: "a whole number from 0 to 100" },
  duration_s: { whole: true, min: 1, max: 86_400, says: "a whole number from 1 to 86400" },
} as const;

/** Reads a PUT body. Strict: a number sent as text, or a misspelt field ("latency"), is
 * refused rather than guessed at. Returns the error message when the body is not valid. */
export function parseSettings(
  body: unknown,
): { settings: FaultSettings; durationS: number | null } | string {
  if (typeof body !== "object" || body === null || Array.isArray(body)) {
    return "the body must be a JSON object";
  }
  const values: Record<string, number> = {};
  for (const [name, value] of Object.entries(body)) {
    if (!Object.hasOwn(RULES, name)) {
      return `unknown field ${name}; the fields are ${Object.keys(RULES).join(", ")}`;
    }
    const rule = RULES[name as keyof typeof RULES];
    const valid =
      typeof value === "number" &&
      (!rule.whole || Number.isInteger(value)) &&
      value >= rule.min &&
      value <= rule.max;
    if (!valid) {
      return `${name} must be ${rule.says}`;
    }
    values[name] = value;
  }
  return {
    settings: {
      error_rate: values["error_rate"] ?? 0,
      latency_ms: values["latency_ms"] ?? 0,
      leak_mb_per_s: values["leak_mb_per_s"] ?? 0,
    },
    durationS: values["duration_s"] ?? null,
  };
}

export interface FaultsOptions {
  readonly now?: () => Date;
  readonly draw?: () => number;
  readonly exitProcess?: (code: number) => void;
  readonly leakCapMb?: number;
}

/** The faults in force. Tests replace the clock, the random draw, the exit and the cap. */
export class Faults {
  readonly now: () => Date;
  readonly draw: () => number;
  readonly exitProcess: (code: number) => void;
  readonly leakCapMb: number;
  #on: FaultSettings = OFF;
  #expires: Date | null = null;
  #leaked: Buffer[] = []; // one megabyte each

  constructor(options: FaultsOptions = {}) {
    this.now = options.now ?? (() => new Date());
    this.draw = options.draw ?? Math.random;
    this.exitProcess = options.exitProcess ?? ((code) => process.exit(code));
    this.leakCapMb = options.leakCapMb ?? LEAK_CAP_MB;
  }

  /** The faults in force, switched off first if their time is up. */
  active(): FaultSettings {
    if (this.#expires !== null && this.now() >= this.#expires) {
      this.clear();
    }
    return this.#on;
  }

  apply(settings: FaultSettings, durationS: number | null): FaultState {
    this.#on = settings;
    this.#expires = durationS === null ? null : new Date(this.now().getTime() + durationS * 1000);
    if (settings.leak_mb_per_s === 0) {
      this.#leaked = []; // no leak any more: what it held is freed
    }
    return this.state();
  }

  clear(): FaultState {
    this.#on = OFF;
    this.#expires = null;
    this.#leaked = [];
    return this.state();
  }

  state(): FaultState {
    const on = this.active();
    return {
      ...on,
      leaked_mb: this.#leaked.length,
      expires_at: this.#expires === null ? null : this.#expires.toISOString(),
    };
  }

  /** Adds one second of leak, up to the cap. Each megabyte is filled with ones, so it
   * really occupies memory (an untouched allocation may not). */
  grow(): void {
    const megabytes = Math.min(this.active().leak_mb_per_s, this.leakCapMb - this.#leaked.length);
    for (let i = 0; i < megabytes; i++) {
      this.#leaked.push(Buffer.alloc(MEGABYTE, 1));
    }
  }

  /** Before a request of the shop's: first the latency, then perhaps an error. */
  async strike(): Promise<void> {
    const on = this.active();
    if (on.latency_ms > 0) {
      await sleep(on.latency_ms);
    }
    if (on.error_rate > 0 && this.draw() < on.error_rate) {
      throw new InjectedError();
    }
  }
}

/** Grows the leak every second; the timer does not keep the process alive. */
export function startLeaking(faults: Faults): NodeJS.Timeout {
  return setInterval(() => faults.grow(), 1000).unref();
}

/** The admin routes, behind the token. Marked untracked: the request hooks skip them. */
export function adminRoutes(faults: Faults, token: string) {
  const wanted = sha256(token);
  return async (admin: FastifyInstance): Promise<void> => {
    // Before the body is read: a request without the token learns nothing.
    admin.addHook("onRequest", async (request, reply) => {
      const reason = refusal(request, wanted);
      if (reason !== null) {
        admin.log.warn(
          { method: request.method, path: request.url.replace(/\?.*$/s, ""), reason },
          "admin request refused",
        );
        return reply
          .code(401)
          .header("www-authenticate", 'Bearer realm="shop-admin"')
          .send({ error: "unauthorized", message: "a valid admin token is required" });
      }
    });

    const untracked = { config: { untracked: true } };
    admin.get("/admin/faults", untracked, async () => faults.state());
    admin.put("/admin/faults", untracked, async (request, reply) => {
      const parsed = parseSettings(request.body);
      if (typeof parsed === "string") {
        return reply.code(400).send({ error: "invalid_request", message: parsed });
      }
      return faults.apply(parsed.settings, parsed.durationS);
    });
    admin.delete("/admin/faults", untracked, async () => faults.clear());
    admin.post("/admin/crash", untracked, async (_request, reply) => {
      // Ends the process without a word, as a real crash would.
      setTimeout(() => faults.exitProcess(1), CRASH_DELAY_MS);
      return reply.code(202).send({ status: "crashing" });
    });
    admin.all("/admin/*", untracked, async (request, reply) =>
      reply.code(404).send({
        error: "not_found",
        message: `no route for ${request.method} ${request.url}`,
      }),
    );
  };
}

/** null when the token is right. Both sides are hashed first, so the comparison takes the
 * same time whatever the length. */
function refusal(request: FastifyRequest, wanted: Buffer): "no_token" | "wrong_token" | null {
  const header = request.headers.authorization ?? "";
  const given = header.startsWith("Bearer ") ? header.slice("Bearer ".length) : "";
  if (given === "") {
    return "no_token";
  }
  return timingSafeEqual(sha256(given), wanted) ? null : "wrong_token";
}

function sha256(text: string): Buffer {
  return createHash("sha256").update(text).digest();
}
