/** The storefront's settings: environment variables, with defaults for the laptop. */

export const SERVICE = "shop-storefront";

/** Log levels every shop service uses, by these names (ADR 0014). */
export const LOG_LEVELS = ["debug", "info", "warn", "error", "fatal"] as const;
export type LogLevel = (typeof LOG_LEVELS)[number];

export interface Config {
  readonly host: string;
  readonly port: number;
  /** Base URL of shop-orders, without a trailing slash. */
  readonly ordersUrl: string;
  /** How long checkout waits for shop-orders before giving up. */
  readonly ordersTimeoutMs: number;
  readonly logLevel: LogLevel;
  /** Carts kept in memory; past this, the least recently used one is dropped. */
  readonly maxCarts: number;
  /** Switches on the fault hooks (/admin/..., ADR 0018). Empty: the routes do not exist. */
  readonly faultToken: string;
}

type Env = Readonly<Record<string, string | undefined>>;

/** Reads the settings; throws with the variable's name when a value is not valid. */
export function loadConfig(env: Env = process.env): Config {
  return {
    host: env["HOST"] ?? "0.0.0.0",
    port: integer(env, "PORT", 8100, 0, 65_535),
    ordersUrl: baseUrl(env, "ORDERS_URL", "http://127.0.0.1:8101"),
    ordersTimeoutMs: integer(env, "ORDERS_TIMEOUT_MS", 2_000, 1, 60_000),
    logLevel: logLevel(env, "LOG_LEVEL", "info"),
    maxCarts: integer(env, "MAX_CARTS", 10_000, 1, 1_000_000),
    faultToken: secret(env, "FAULT_TOKEN"),
  };
}

function integer(env: Env, name: string, fallback: number, min: number, max: number): number {
  const raw = env[name];
  if (raw === undefined || raw === "") {
    return fallback;
  }
  const value = Number(raw);
  if (!Number.isInteger(value) || value < min || value > max) {
    throw new Error(`${name} must be a whole number from ${min} to ${max}, got "${raw}"`);
  }
  return value;
}

/** A token; empty means off. The message gives its length only, never the token itself. */
function secret(env: Env, name: string): string {
  const raw = env[name] ?? "";
  if (raw !== "" && (raw.length < 16 || raw.length > 256)) {
    throw new Error(
      `${name} must be 16 to 256 characters, or empty to leave the fault hooks off; got ${raw.length} characters`,
    );
  }
  return raw;
}

function baseUrl(env: Env, name: string, fallback: string): string {
  const raw = env[name] || fallback;
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error(`${name} must be a URL such as http://shop-orders:8101, got "${raw}"`);
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error(`${name} must use http or https, got "${raw}"`);
  }
  return url.href.replace(/\/+$/, "");
}

function logLevel(env: Env, name: string, fallback: LogLevel): LogLevel {
  const raw = env[name] || fallback;
  const level = LOG_LEVELS.find((l) => l === raw);
  if (level === undefined) {
    throw new Error(`${name} must be one of ${LOG_LEVELS.join(", ")}, got "${raw}"`);
  }
  return level;
}
