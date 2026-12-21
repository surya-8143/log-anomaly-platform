// Generated from contracts/logs.parsed.schema.json.
// Do not edit: change the schema, then run `task contracts:generate`.

/**
 * One message on the topic logs.parsed: one log line of a monitored service, with its template. Written by log-ingestor (ADR 0026); the Kafka key is the service name, so one service's lines stay in order. Delivered at least once: readers drop repeats by event_id. The topic also carries progress markers (logs.parsed.progress.schema.json, ADR 0039), told apart by the Kafka header kind=progress: a message with that header is not a log line. Readers ignore fields they do not know (ADR 0027).
 */
export interface ParsedLogEvent {
  /**
   * The line's ID: a hash of its content, so the same line always has the same ID.
   */
  event_id: string;
  /**
   * When the service wrote the line. log-ingestor writes UTC (Z), to the microsecond.
   */
  time: string;
  /**
   * The service that wrote the line, such as shop-orders.
   */
  service: string;
  /**
   * The line's level in lowercase: debug, info, warn, error or fatal for the shop (ADR 0014). Null for a line that was not JSON.
   */
  severity: string | null;
  /**
   * The line's fixed text (msg), or the whole line if it was not JSON.
   */
  message: string;
  /**
   * The template's ID from Drain3. It never changes, also across restarts of log-ingestor.
   */
  template_id: number;
  /**
   * The template's text when the line was parsed. <*> marks a word that varies; <NUM>, <IP>, <PATH> mark masked values. It can grow more general later; the ID stays.
   */
  template: string;
  /**
   * The line's other fields (status_code, route, err, ...), as JSON values.
   */
  attributes: {
    [k: string]: unknown;
  };
  /**
   * The W3C trace ID of the request the line belongs to (ADR 0017), or null.
   */
  trace_id: string | null;
  /**
   * The span ID within that trace, or null.
   */
  span_id: string | null;
  /**
   * Where the service wrote the line, or null if unknown.
   */
  stream: "stdout" | "stderr" | null;
}
