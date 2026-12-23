/**
 * The pipeline's capacity (task 8.2, ADR 0074): log lines into logs.raw at rising rates,
 * through Redpanda's HTTP Proxy, while log-ingestor's and the detector's metrics show
 * whether they keep up. deploy/tests/test_perf.py runs it in the perf project's k6
 * container (`task perf`), which reaches the services by their Compose names.
 *
 * Each step is two scenarios: `lines_<rate>` sends the recorded busy minute's traces, in
 * chunks, at that many lines a second; `watch_<rate>` reads the metrics every 5 s and
 * records how fast each consumer read and how fast its lag grew. After the last step,
 * `drain` times how long they take to catch up. handleSummary writes everything to
 * /results/ingest.json, by step (`{step:<rate>}`).
 *
 * Settings: PERF_RATES (lines a second, comma-separated), PERF_STEP_S, PERF_LINES (the
 * recorded minute), PERF_PROXY, PERF_INGESTOR_METRICS, PERF_DETECTOR_METRICS.
 */
import exec from "k6/execution";
import http from "k6/http";
import { SharedArray } from "k6/data";
import { Counter, Trend } from "k6/metrics";
import type { Options, Scenario } from "k6/options";
import { sleep } from "k6";

import {
  chunksOf,
  linesIn,
  ratePerSecond,
  recordsOf,
  sendsPerMinute,
  slope,
  stepsOf,
  total,
  tracesOf,
  type Chunk,
  type RecordedLine,
  type Sample,
} from "./ingest-data.ts";

// Up to 4,000: with 8,000 too, the storefront's partition of logs.raw would near its 1 GB
// (deploy/redpanda/create-topics.sh), and lines could go before they are read.
const RATES = (__ENV["PERF_RATES"] ?? "125,250,500,1000,2000,4000").split(",").map(Number);
const STEP_S = Number(__ENV["PERF_STEP_S"] ?? "120");
const SETTLE_S = 20; // the start of a step, left out of its measurements
const WATCH_EVERY_S = 5; // as often as the services refresh their lag (LAG_EVERY_S)
const DRAIN_MAX_S = 10 * 60;
// Caught up: no more than this many messages left to read (progress markers keep
// coming, so a lag read at any moment may not be 0).
const CAUGHT_UP = 10;
const CHUNK_LINES = 200; // about what the Collector's batches hold under load (100-500)
const PROXY = __ENV["PERF_PROXY"] ?? "http://redpanda:8082";
const INGESTOR = __ENV["PERF_INGESTOR_METRICS"] ?? "http://log-ingestor:8110/metrics";
const DETECTOR = __ENV["PERF_DETECTOR_METRICS"] ?? "http://detector:8130/metrics";

// The recorded busy minute (ADR 0044's normal-busy case), in chunks of whole traces, read
// once and shared by every VU.
const CHUNKS = new SharedArray<Chunk>("chunks", () => {
  const recorded = JSON.parse(open(__ENV["PERF_LINES"] ?? "/scripts/recorded/normal-busy.json"));
  const lines: RecordedLine[] = Array.isArray(recorded) ? recorded : recorded.lines;
  return chunksOf(tracesOf(lines), CHUNK_LINES);
});
const LINES_PER_SEND =
  Array.from({ length: CHUNKS.length }, (_, i) => linesIn(CHUNKS[i] as Chunk)).reduce(
    (a, b) => a + b,
    0,
  ) / CHUNKS.length;

const linesSent = new Counter("lines_sent");
const messagesSent = new Counter("messages_sent");
const sendFailed = new Counter("sends_failed");
const ingestorRate = new Trend("ingestor_lines_per_s");
const detectorRate = new Trend("detector_lines_per_s");
const ingestorLagGrowth = new Trend("ingestor_lag_growth_messages_per_s");
const detectorLagGrowth = new Trend("detector_lag_growth_lines_per_s");
const ingestorLagEnd = new Trend("ingestor_lag_messages");
const detectorLagEnd = new Trend("detector_lag_lines");
const ingestorDrain = new Trend("ingestor_drain_s");
const detectorDrain = new Trend("detector_drain_s");
const detectorLagLeft = new Trend("detector_lag_left_lines");

const steps = stepsOf(RATES, STEP_S);
const scenarios: Record<string, Scenario> = {};
for (const step of steps) {
  const tags = { step: String(step.rate) };
  scenarios[`lines_${step.rate}`] = {
    // An open model: requests start at the rate whether or not the proxy keeps up.
    executor: "constant-arrival-rate",
    exec: "send",
    rate: sendsPerMinute(step.rate, LINES_PER_SEND),
    timeUnit: "1m",
    startTime: `${step.startS}s`,
    duration: `${step.durationS}s`,
    preAllocatedVUs: 10,
    maxVUs: 200,
    tags,
  };
  scenarios[`watch_${step.rate}`] = {
    executor: "per-vu-iterations",
    exec: "watch",
    vus: 1,
    iterations: 1,
    startTime: `${step.startS}s`,
    maxDuration: `${step.durationS + 15}s`,
    tags,
  };
}
scenarios["drain"] = {
  executor: "per-vu-iterations",
  exec: "drain",
  vus: 1,
  iterations: 1,
  startTime: `${steps.length * STEP_S}s`,
  maxDuration: `${DRAIN_MAX_S + 30}s`,
  tags: { step: "drain" },
};

// Thresholds that always pass, one per step and metric: k6's summary reports a metric's
// values for a tag only when a threshold names it.
const thresholds: Record<string, string[]> = {};
for (const step of [...RATES.map(String), "drain"]) {
  for (const counter of ["lines_sent", "messages_sent", "sends_failed"]) {
    thresholds[`${counter}{step:${step}}`] = ["count>=0"];
  }
  for (const trend of [
    "ingestor_lines_per_s",
    "detector_lines_per_s",
    "ingestor_lag_growth_messages_per_s",
    "detector_lag_growth_lines_per_s",
    "ingestor_lag_messages",
    "detector_lag_lines",
    "ingestor_drain_s",
    "detector_drain_s",
    "detector_lag_left_lines",
    "http_req_duration",
  ]) {
    thresholds[`${trend}{step:${step}}`] = ["max<1e15"];
  }
}
for (const rate of RATES) thresholds[`dropped_iterations{scenario:lines_${rate}}`] = ["count>=0"];

export const options: Options = {
  scenarios,
  thresholds,
  // Not `url`: each request is the same proxy URL anyway, and the metrics' names are set.
  systemTags: ["status", "method", "name", "scenario", "expected_response", "error_code"],
  summaryTrendStats: ["avg", "min", "max", "p(50)", "p(95)"],
};

/** One request: a chunk's traces, as new ones, as the Collector would write them. */
export function send(): void {
  const index = exec.scenario.iterationInTest % CHUNKS.length;
  const chunk = CHUNKS[index] as Chunk;
  // A number of this send, unique in the run: the VU's and its own count.
  const sendNumber = exec.vu.idInTest * 2 ** 32 + exec.vu.iterationInInstance;
  const records = recordsOf(chunk, Date.now() * 1000, sendNumber);
  const response = http.post(`${PROXY}/topics/logs.raw`, JSON.stringify({ records }), {
    headers: { "Content-Type": "application/vnd.kafka.json.v2+json" },
    tags: { name: "produce" },
  });
  // Each record's offset, or its error: a 200 can still hold refused records.
  const refused = response.status !== 200 || String(response.body ?? "").includes("error_code");
  if (refused) {
    sendFailed.add(1);
    return;
  }
  linesSent.add(linesIn(chunk));
  messagesSent.add(records.length);
}

interface Reading {
  atS: number;
  ingestorLag: number;
  ingestorRecords: number;
  detectorLag: number;
  detectorLines: number;
}

function read(): Reading | null {
  const ingestor = http.get(INGESTOR, { tags: { name: "metrics" } });
  const detector = http.get(DETECTOR, { tags: { name: "metrics" } });
  if (ingestor.status !== 200 || detector.status !== 200) return null;
  const a = String(ingestor.body ?? "");
  const b = String(detector.body ?? "");
  const values = [
    total(a, "ingestor_consumer_lag_messages"),
    total(a, "ingestor_records_total"),
    total(b, "detector_consumer_lag_messages"),
    total(b, "detector_lines_total"),
  ];
  if (values.some((value) => value === null)) return null;
  const [ingestorLag, ingestorRecords, detectorLag, detectorLines] = values as number[];
  return {
    atS: Date.now() / 1000,
    ingestorLag: ingestorLag ?? 0,
    ingestorRecords: ingestorRecords ?? 0,
    detectorLag: detectorLag ?? 0,
    detectorLines: detectorLines ?? 0,
  };
}

/** A step's measurements, from its settled part: rates read and lag growth. */
export function watch(): void {
  const started = Date.now() / 1000;
  sleep(SETTLE_S);
  const readings: Reading[] = [];
  while (Date.now() / 1000 - started < STEP_S - 1) {
    const reading = read();
    if (reading !== null) readings.push(reading);
    sleep(WATCH_EVERY_S);
  }
  const first = readings[0];
  const last = readings[readings.length - 1];
  if (first === undefined || last === undefined || readings.length < 3) return;
  const series = (pick: (r: Reading) => number): Sample[] =>
    readings.map((r) => ({ atS: r.atS, value: pick(r) }));
  const pair = (pick: (r: Reading) => number): [Sample, Sample] => [
    { atS: first.atS, value: pick(first) },
    { atS: last.atS, value: pick(last) },
  ];
  ingestorRate.add(ratePerSecond(...pair((r) => r.ingestorRecords)));
  detectorRate.add(ratePerSecond(...pair((r) => r.detectorLines)));
  ingestorLagGrowth.add(slope(series((r) => r.ingestorLag)));
  detectorLagGrowth.add(slope(series((r) => r.detectorLag)));
  ingestorLagEnd.add(last.ingestorLag);
  detectorLagEnd.add(last.detectorLag);
}

/**
 * After the last step: how long each consumer takes to read what is left (-1: not within
 * DRAIN_MAX_S), and what the detector still had then.
 */
export function drain(): void {
  const started = Date.now() / 1000;
  const caughtUp = { ingestor: -1, detector: -1 };
  let streak = { ingestor: 0, detector: 0 };
  let last: Reading | null = null;
  while (Date.now() / 1000 - started < DRAIN_MAX_S) {
    const reading = read();
    if (reading !== null) {
      last = reading;
      const at = reading.atS - started;
      streak = {
        ingestor: reading.ingestorLag <= CAUGHT_UP ? streak.ingestor + 1 : 0,
        detector: reading.detectorLag <= CAUGHT_UP ? streak.detector + 1 : 0,
      };
      // Two readings in a row: the time of the first.
      if (caughtUp.ingestor < 0 && streak.ingestor >= 2) caughtUp.ingestor = at - WATCH_EVERY_S;
      if (caughtUp.detector < 0 && streak.detector >= 2) caughtUp.detector = at - WATCH_EVERY_S;
      if (caughtUp.ingestor >= 0 && caughtUp.detector >= 0) break;
    }
    sleep(WATCH_EVERY_S);
  }
  ingestorDrain.add(caughtUp.ingestor);
  detectorDrain.add(caughtUp.detector);
  detectorLagLeft.add(last?.detectorLag ?? -1);
}

export function handleSummary(data: object): Record<string, string> {
  return {
    "/results/ingest.json": JSON.stringify(
      {
        linesPerSend: LINES_PER_SEND,
        rates: RATES,
        stepS: STEP_S,
        settleS: SETTLE_S,
        summary: data,
      },
      null,
      1,
    ),
    stdout: `ingest: ${RATES.length} steps of ${STEP_S} s, ${LINES_PER_SEND.toFixed(0)} lines a send; summary in /results/ingest.json\n`,
  };
}
