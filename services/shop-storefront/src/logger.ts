/**
 * The JSON log line every shop service writes (ADR 0014), one object per line on stdout:
 *
 *   {"level":"info","time":"2026-12-15T09:00:00.000Z","service":"shop-storefront",
 *    "request_id":"…","trace_id":"4bf9…","span_id":"00f0…","cart_id":"…","msg":"cart created"}
 *
 * - `msg` is fixed text, so the log parser (Drain3) sees one template per kind of event;
 *   the values that change go in their own fields.
 * - `level` is a name ("info"), not pino's number (30).
 * - Lines written while handling a request carry `request_id`, `trace_id` and `span_id`
 *   (ADR 0017): the request's logger has them bound, in `app.ts`'s first hook.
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
