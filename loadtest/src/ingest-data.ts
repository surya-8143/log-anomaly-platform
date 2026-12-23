/**
 * The pure parts of the ingestion load test (task 8.2, ADR 0074): a recorded minute of the
 * shop's lines made into the Kafka messages the Collector would write to logs.raw, the
 * steps of rising rates, and what the services' Prometheus metrics say. ingest.ts runs
 * them in k6; test/ingest-data.test.ts tests them.
 */

/** A recorded line (ADR 0044): its time, service, level, message, fields and trace ID. */
export type RecordedLine = readonly [
  time: string,
  service: string,
  level: string,
  message: string,
  attributes: Readonly<Record<string, unknown>>,
  traceId: string | null,
];

/** One trace's lines in time order; a line with no trace ID is a trace of its own. */
export type Trace = readonly RecordedLine[];

/** Whole traces, sent together in one request. */
export type Chunk = readonly Trace[];

/** The shop's lines in traces, in the order each trace began. */
export function tracesOf(lines: readonly RecordedLine[]): Trace[] {
  const ordered = [...lines].sort((a, b) => microsOfDay(a[0]) - microsOfDay(b[0]));
  const byId = new Map<string, RecordedLine[]>();
  const traces: RecordedLine[][] = [];
  for (const line of ordered) {
    const id = line[5];
    if (id === null) {
      traces.push([line]);
      continue;
    }
    let trace = byId.get(id);
    if (trace === undefined) {
      trace = [];
      byId.set(id, trace);
      traces.push(trace);
    }
    trace.push(line);
  }
  return traces;
}

/** Traces packed in order into chunks of at least `size` lines (the last may be smaller). */
export function chunksOf(traces: readonly Trace[], size: number): Chunk[] {
  const chunks: Trace[][] = [];
  let chunk: Trace[] = [];
  let lines = 0;
  for (const trace of traces) {
    chunk.push(trace);
    lines += trace.length;
    if (lines >= size) {
      chunks.push(chunk);
      chunk = [];
      lines = 0;
    }
  }
  if (chunk.length > 0) chunks.push(chunk);
  return chunks;
}

export function linesIn(chunk: Chunk): number {
  return chunk.reduce((sum, trace) => sum + trace.length, 0);
}

/**
 * A time's place in its day, in microseconds, from its text (`...T19:26:00.028000+00:00`).
 * Only the differences within a trace are used, and a recorded minute is inside one day.
 */
export function microsOfDay(time: string): number {
  const found = /T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?/.exec(time);
  if (found === null) throw new Error(`not a time: ${time}`);
  const [, h, m, s, fraction] = found;
  const seconds = Number(h) * 3600 + Number(m) * 60 + Number(s);
  return seconds * 1_000_000 + Number((fraction ?? "").padEnd(6, "0"));
}

/** OpenTelemetry's JSON for a value, as the Collector writes a JSON line's fields. */
export type AnyValue = { stringValue: string } | { doubleValue: number } | { boolValue: boolean };

export function wrap(value: unknown): AnyValue {
  if (typeof value === "string") return { stringValue: value };
  // The Collector reads every JSON number as a double, status codes too.
  if (typeof value === "number") return { doubleValue: value };
  if (typeof value === "boolean") return { boolValue: value };
  return { stringValue: JSON.stringify(value) };
}

export interface KeyValue {
  key: string;
  value: AnyValue;
}

export interface LogRecord {
  timeUnixNano: string;
  observedTimeUnixNano: string;
  severityNumber: number;
  severityText: string;
  body: { stringValue: string };
  attributes: KeyValue[];
  traceId?: string;
}

/** What the Collector writes to logs.raw: one service's records (ADR 0024). */
export interface OtlpLogs {
  resourceLogs: {
    resource: { attributes: KeyValue[] };
    scopeLogs: { scope: { name: string }; logRecords: LogRecord[] }[];
  }[];
}

/** A record of Redpanda's HTTP Proxy: key and value as JSON (`application/vnd.kafka.json.v2+json`). */
export interface ProxyRecord {
  key: string;
  value: OtlpLogs;
}

// OpenTelemetry's severity numbers for the shop's levels.
const SEVERITY: Readonly<Record<string, number>> = {
  debug: 5,
  info: 9,
  warn: 13,
  error: 17,
  fatal: 21,
};

export const SCOPE = "loadtest/ingest.ts"; // in place of the Collector's file_log receiver

/**
 * A chunk as the Collector would send it now: one Kafka message per service, keyed by the
 * service so that its lines stay in one partition, in order. Every trace starts at
 * `startMicros` (microseconds since 1970), its lines as far apart as when they were
 * recorded. `send` makes the trace IDs new: the same chunk sent twice holds other traces.
 */
export function recordsOf(chunk: Chunk, startMicros: number, send: number): ProxyRecord[] {
  const prefix = send.toString(16).padStart(16, "0").slice(-16);
  const byService = new Map<string, LogRecord[]>();
  for (const trace of chunk) {
    const first = trace[0];
    if (first === undefined) continue;
    const began = microsOfDay(first[0]);
    for (const [time, service, level, message, attributes, traceId] of trace) {
      const nanos = `${startMicros + (microsOfDay(time) - began)}000`;
      const record: LogRecord = {
        timeUnixNano: nanos,
        observedTimeUnixNano: nanos,
        severityNumber: SEVERITY[level] ?? 0,
        severityText: level,
        body: { stringValue: message },
        attributes: [
          ...Object.entries(attributes).map(([key, value]) => ({ key, value: wrap(value) })),
          { key: "log.iostream", value: { stringValue: "stdout" } },
        ],
      };
      // A new trace ID of 32 hex characters: this send's number, then the recorded ID's end.
      if (traceId !== null) record.traceId = prefix + traceId.slice(-16).padStart(16, "0");
      let records = byService.get(service);
      if (records === undefined) {
        records = [];
        byService.set(service, records);
      }
      records.push(record);
    }
  }
  return [...byService].map(([service, logRecords]) => ({
    key: service,
    value: {
      resourceLogs: [
        {
          resource: { attributes: [{ key: "service.name", value: { stringValue: service } }] },
          scopeLogs: [{ scope: { name: SCOPE }, logRecords }],
        },
      ],
    },
  }));
}

/** The steps: each rate in lines a second, held for `stepS` seconds, one after another. */
export interface Step {
  rate: number;
  startS: number;
  durationS: number;
}

export function stepsOf(rates: readonly number[], stepS: number): Step[] {
  return rates.map((rate, i) => ({ rate, startS: i * stepS, durationS: stepS }));
}

/**
 * Requests a minute for a rate of lines a second, when a request holds `linesPerSend`
 * lines on average (k6's arrival rate counts whole iterations). At least one.
 */
export function sendsPerMinute(rate: number, linesPerSend: number): number {
  return Math.max(1, Math.round((rate * 60) / linesPerSend));
}

/**
 * The sum of a metric's values over all its label sets, from Prometheus's text format;
 * null when the metric is not there. `name` is matched whole: `x_total` is not
 * `x_created`.
 */
export function total(text: string, name: string): number | null {
  let sum = 0;
  let found = false;
  for (const line of text.split("\n")) {
    if (line.startsWith("#")) continue;
    const match = /^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{[^}]*\})?\s+(\S+)/.exec(line);
    if (match?.[1] !== name) continue;
    sum += Number(match[2]);
    found = true;
  }
  return found ? sum : null;
}

export interface Sample {
  atS: number;
  value: number;
}

/** The least-squares slope of the samples, in their value per second; 0 for fewer than 2. */
export function slope(samples: readonly Sample[]): number {
  const n = samples.length;
  if (n < 2) return 0;
  const meanT = samples.reduce((sum, s) => sum + s.atS, 0) / n;
  const meanV = samples.reduce((sum, s) => sum + s.value, 0) / n;
  let up = 0;
  let down = 0;
  for (const s of samples) {
    up += (s.atS - meanT) * (s.value - meanV);
    down += (s.atS - meanT) ** 2;
  }
  return down === 0 ? 0 : up / down;
}

/** How a counter grew between two samples, a second; 0 if no time passed. */
export function ratePerSecond(first: Sample, last: Sample): number {
  const seconds = last.atS - first.atS;
  return seconds > 0 ? (last.value - first.value) / seconds : 0;
}
