/**
 * The JSON log line every shop service writes (ADR 0014), one object per line on stdout:
 *
 *   {"level":"info","time":"2026-12-15T09:00:00.000Z","service":"shop-storefront",
 *    "request_id":"…","cart_id":"…","msg":"cart created"}
 *
 * - `msg` is fixed text, so the log parser (Drain3) sees one template per kind of event;
 *   the values that change go in their own fields.
 * - `level` is a name ("info"), not pino's number (30).
 * - `trace_id` and `span_id` join in task 3.4 (OpenTelemetry).
 */
import { pino, stdTimeFunctions, type DestinationStream, type Logger } from "pino";

import { SERVICE, type LogLevel } from "./config.ts";

export function createLogger(level: LogLevel, destination?: DestinationStream): Logger {
  const options = {
    level,
    // No pid or hostname: in Docker the container already says where a line came from.
    base: { service: SERVICE },
    messageKey: "msg",
    timestamp: stdTimeFunctions.isoTime,
    formatters: { level: (label: string) => ({ level: label }) },
  };
  return destination === undefined ? pino(options) : pino(options, destination);
}
