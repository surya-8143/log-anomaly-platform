/**
 * The entry point, `node src/server.ts`, as Compose runs it: a separate process, with
 * settings from its environment. It ends with an exit code and says why in one JSON line.
 */
import { spawn, type ChildProcess } from "node:child_process";
import { createServer, type AddressInfo } from "node:net";
import path from "node:path";

import { afterEach, describe, expect, it, vi } from "vitest";

import type { LogLine } from "./helpers.ts";

const SERVER = path.join(import.meta.dirname, "..", "src", "server.ts");

/** The storefront's own settings: none from the laptop's environment (a FAULT_TOKEN in
 * .env, say) leaks into these tests. */
const SETTINGS = new Set([
  "HOST",
  "PORT",
  "ORDERS_URL",
  "ORDERS_TIMEOUT_MS",
  "LOG_LEVEL",
  "MAX_CARTS",
  "FAULT_TOKEN",
]);

interface Running {
  readonly child: ChildProcess;
  /** Every stdout line, parsed: each one must be JSON. */
  lines(): LogLine[];
  stderr(): string;
  /** The exit code; null when a signal ended the process. */
  readonly exited: Promise<number | null>;
}

const running: Running[] = [];
afterEach(() => {
  for (const { child } of running.splice(0)) {
    child.kill();
  }
});

function start(env: Record<string, string>): Running {
  const inherited = Object.entries(process.env).filter(([name]) => !SETTINGS.has(name));
  const child = spawn(process.execPath, [SERVER], {
    env: { ...Object.fromEntries(inherited), ...env },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let out = "";
  let err = "";
  child.stdout?.setEncoding("utf8").on("data", (chunk: string) => (out += chunk));
  child.stderr?.setEncoding("utf8").on("data", (chunk: string) => (err += chunk));
  // "close", not "exit": by then all of stdout and stderr has been read.
  const exited = new Promise<number | null>((resolve) => child.once("close", resolve));
  const server: Running = {
    child,
    lines: () =>
      out
        .split("\n")
        .filter((line) => line !== "")
        .map((line) => JSON.parse(line) as LogLine),
    stderr: () => err,
    exited,
  };
  running.push(server);
  return server;
}

/** Waits for the first line with these fields: starting Node takes a moment. */
function lineWith(server: Running, match: LogLine): Promise<LogLine> {
  return vi.waitFor(
    () => {
      const found = server
        .lines()
        .find((line) => Object.entries(match).every(([key, value]) => line[key] === value));
      if (found === undefined) {
        throw new Error(
          `no line with ${JSON.stringify(match)} in ${JSON.stringify(server.lines())}`,
        );
      }
      return found;
    },
    { timeout: 10_000, interval: 20 },
  );
}

describe("node src/server.ts", { timeout: 15_000 }, () => {
  it("refuses a setting that is not valid, in one JSON line and exit code 2", async () => {
    const server = start({ PORT: "eighty" });

    expect(await server.exited).toBe(2);

    expect(server.lines()).toEqual([
      expect.objectContaining({
        level: "fatal",
        msg: "invalid settings",
        detail: expect.stringMatching(/^PORT /),
      }),
    ]);
    expect(server.stderr()).toBe("");
  });

  it("fails in one line, with exit code 1, when its port is taken", async () => {
    const taken = createServer();
    await new Promise<void>((resolve) => taken.listen(0, "127.0.0.1", resolve));
    const { port } = taken.address() as AddressInfo;
    try {
      const server = start({ HOST: "127.0.0.1", PORT: String(port) });

      expect(await server.exited).toBe(1);

      // Not "storefront started": it never started.
      expect(server.lines().map((line) => line["msg"])).toEqual([
        "storefront starting",
        "storefront failed to start",
      ]);
      expect(server.lines()[1]).toMatchObject({ level: "fatal", err: { code: "EADDRINUSE" } });
    } finally {
      await new Promise<void>((resolve) => taken.close(() => resolve()));
    }
  });

  it("starts and answers its probe", async () => {
    const server = start({ HOST: "127.0.0.1", PORT: "0" });

    const started = await lineWith(server, { msg: "storefront started" });
    const probe = await fetch(`${String(started["address"])}/healthz`);

    expect(probe.status).toBe(200);
    expect(server.lines()[0]).toMatchObject({ msg: "storefront starting", fault_hooks: false });
  });

  // Windows cannot send a process SIGTERM: kill() there ends it at once. CI runs this.
  it.skipIf(process.platform === "win32")(
    "finishes and exits 0 on SIGTERM, as Compose stops it",
    async () => {
      const server = start({ HOST: "127.0.0.1", PORT: "0" });
      await lineWith(server, { msg: "storefront started" });

      server.child.kill("SIGTERM");

      expect(await server.exited).toBe(0);
      expect(server.lines().at(-1)).toMatchObject({
        msg: "storefront stopping",
        signal: "SIGTERM",
      });
    },
  );
});
