// Generated from contracts/anomalies.schema.json.
// Do not edit: change the schema, then run `task contracts:generate`.

/**
 * One message on the topic anomalies: something the detector judged unusual, either one service's minute (kind window, the window model, ADR 0033) or one request (kind trace, the trace model, ADR 0034). Written by the detector (ADR 0035, 0036); the Kafka key is the first of services. Delivered at least once: readers drop repeats by anomaly_id. The topic also carries the detector's progress markers (contracts/anomalies.progress.schema.json, ADR 0040), told apart by the Kafka header kind=progress; an anomaly has no kind header. Readers ignore fields they do not know (ADR 0027).
 */
export interface Anomaly {
  /**
   * A hash of what was judged and by which model version: the same verdict always has the same ID.
   */
  anomaly_id: string;
  /**
   * window: one service's minute scored at or above its threshold. trace: one request whose lines are not a known pattern.
   */
  kind: "window" | "trace";
  /**
   * When the detector raised it, by the detector's clock (UTC). The lines' own times are start and end.
   */
  detected_at: string;
  /**
   * window: the minute's start. trace: the time of its first line.
   */
  start: string;
  /**
   * window: the minute's end, not included (start + 60 s). trace: the time of its last line.
   */
  end: string;
  /**
   * window: its one service. trace: the services the request went through, each once, in the order they first wrote.
   *
   * @minItems 1
   */
  services: [string, ...string[]];
  /**
   * trace: the request's W3C trace ID (ADR 0017). window: null.
   */
  trace_id: string | null;
  /**
   * window: the model's score for the minute. trace: null (a pattern is known or not).
   */
  score: number | null;
  /**
   * window: its service's threshold; the minute alerts when score >= threshold. trace: null.
   */
  threshold: number | null;
  /**
   * window: the service's lines in the minute (0 when it wrote nothing). trace: the request's lines.
   */
  lines: number;
  /**
   * How many of those lines have the level error or fatal.
   */
  errors: number;
  /**
   * trace: its lines' keys (ADR 0032) in time order, the first 100 if it has more. window: null.
   *
   * @maxItems 100
   */
  keys: string[] | null;
  /**
   * Its keys that training never saw (window: that service never wrote them in a normal minute; trace: no normal request wrote them), the most common first, at most 3.
   *
   * @maxItems 3
   */
  unseen: [] | [UnseenKey] | [UnseenKey, UnseenKey] | [UnseenKey, UnseenKey, UnseenKey];
  /**
   * The registered model that judged it: shop_windows (kind window) or shop_traces (kind trace).
   */
  model: "shop_windows" | "shop_traces";
  /**
   * That model's version in the MLflow registry, or null when the detector loaded it from a folder.
   */
  model_version: number | null;
}
/**
 * A key training never saw, and how many of the anomaly's lines had it.
 */
export interface UnseenKey {
  key: string;
  lines: number;
}
