/** Test helpers: settings, a log capture and a stand-in for shop-orders on a real port. */
import {
  createServer,
  type IncomingHttpHeaders,
  type IncomingMessage,
  type ServerResponse,
} from "node:http";
import type { AddressInfo } from "node:net";
import { Writable } from "node:stream";

import type { TracerProvider } from "@opentelemetry/sdk-trace";
import supertest from "supertest";
import { vi } from "vitest";

import { buildApp } from "../src/app.ts";
import type { Config } from "../src/config.ts";
import type { Faults } from "../src/faults.ts";
import { createLogger } from "../src/logger.ts";
import type { OrdersClient } from "../src/orders.ts";

export function testConfig(overrides: Partial<Config> = {}): Config {
  return {
    host: "127.0.0.1",
    port: 0,
    ordersUrl: "http://127.0.0.1:9", // nothing listens there; tests that call orders override it
    ordersTimeoutMs: 1_000,
    logLevel: "debug",
    maxCarts: 100,
    faultToken: "",
    ...overrides,
  };
}

export type LogLine = Record<string, unknown>;

/** A logger that writes the real JSON lines into memory instead of stdout. */
export function captureLogs(): { logger: ReturnType<typeof createLogger>; lines: () => LogLine[] } {
  const chunks: string[] = [];
  const sink = new Writable({
    write(chunk: Buffer | string, _encoding, done) {
      chunks.push(chunk.toString());
      done();
    },
  });
  const logger = createLogger("debug", sink);
  const lines = (): LogLine[] =>
    chunks
      .join("")
      .split("\n")
      .filter((line) => line !== "")
      .map((line) => JSON.parse(line) as LogLine);
  return { logger, lines };
}

/** Waits for the first log line whose fields equal `match`: the "request completed"
 * line is written just after the answer is sent, so it can arrive a moment later. */
export async function logLine(lines: () => LogLine[], match: LogLine): Promise<LogLine> {
  return vi.waitFor(() => {
    const found = lines().find((line) =>
      Object.entries(match).every(([key, value]) => line[key] === value),
    );
    if (found === undefined) {
      throw new Error(`no log line with ${JSON.stringify(match)}`);
    }
    return found;
  });
}

export interface Shop {
  /** Requests over real HTTP to the running storefront. */
  readonly http: ReturnType<typeof supertest>;
  readonly lines: () => LogLine[];
  close(): Promise<void>;
}

/** The storefront on a free port, logging into memory. */
export async function startShop(
  options: {
    config?: Partial<Config>;
    orders?: OrdersClient;
    tracerProvider?: TracerProvider;
    faults?: Faults;
  } = {},
): Promise<Shop> {
  const { logger, lines } = captureLogs();
  const config = testConfig(options.config);
  const app = buildApp({
    config,
    logger,
    ...(options.orders === undefined ? {} : { orders: options.orders }),
    ...(options.tracerProvider === undefined ? {} : { tracerProvider: options.tracerProvider }),
    ...(options.faults === undefined ? {} : { faults: options.faults }),
  });
  await app.listen({ host: config.host, port: 0 });
  return { http: supertest(app.server), lines, close: () => app.close() };
}

export interface FakeOrders {
  readonly url: string;
  /** The bodies checkout sent, in order. */
  readonly received: unknown[];
  /** The headers of those requests. */
  readonly headers: IncomingHttpHeaders[];
  close(): Promise<void>;
}

type Handler = (body: unknown, response: ServerResponse) => void;

/** An HTTP server standing in for shop-orders; `handle` decides each answer. */
export async function fakeOrders(handle: Handler): Promise<FakeOrders> {
  const received: unknown[] = [];
  const headers: IncomingHttpHeaders[] = [];
  const server = createServer((request: IncomingMessage, response: ServerResponse) => {
    headers.push(request.headers);
    const chunks: Buffer[] = [];
    request.on("data", (chunk: Buffer) => chunks.push(chunk));
    request.on("end", () => {
      const body: unknown = JSON.parse(Buffer.concat(chunks).toString() || "null");
      received.push(body);
      handle(body, response);
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}`,
    received,
    headers,
    close: () =>
      new Promise<void>((resolve) => {
        server.closeAllConnections();
        server.close(() => resolve());
      }),
  };
}

export function json(response: ServerResponse, status: number, body: unknown): void {
  response.writeHead(status, { "content-type": "application/json" });
  response.end(JSON.stringify(body));
}

/** A URL where nothing listens: a port that was just free. */
export async function closedPort(): Promise<string> {
  const server = createServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  await new Promise<void>((resolve) => server.close(() => resolve()));
  return `http://127.0.0.1:${port}`;
}
