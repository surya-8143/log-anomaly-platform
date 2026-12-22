// Generated from contracts/events.live.schema.json.
// Do not edit: change the schema, then run `task contracts:generate`.

/**
 * One message on the topic events.live: something that happened to an incident (opened, escalated, resolved), with the incident as it is when the message is sent. Written by the correlator (ADR 0041, 0055) once it has stored the event, in the order the events happened; the Kafka key is incident_id. Read by the API, which sends it on to the dashboards over its WebSocket. Delivered at least once: readers drop repeats by event_id. Later kinds of message on this topic will have their own schema and a Kafka header kind, as progress markers do (ADR 0040); an incident event has no kind header. Readers ignore fields they do not know (ADR 0027).
 */
export interface IncidentEvent {
  /**
   * The event's number in the correlator's store: later events have higher numbers. At most 2^53 - 1, so a JavaScript number holds it exactly.
   */
  event_id: number;
  /**
   * opened: its first anomaly. escalated: its severity rose. resolved: the detector judged 3 minutes past its latest anomaly and found nothing new.
   */
  kind: "opened" | "escalated" | "resolved";
  /**
   * The incident's severity when the event happened (it only rises).
   */
  severity: "minor" | "major" | "critical";
  /**
   * When the event happened, by the correlator's clock (UTC).
   */
  at: string;
  incident: IncidentState;
}
/**
 * The incident as it is when the message is sent: after later events, if they were sent together. The same fields as the API's incidents.
 */
export interface IncidentState {
  /**
   * Its first anomaly's ID.
   */
  incident_id: string;
  /**
   * open, or resolved (then resolved_at is set).
   */
  status: "open" | "resolved";
  severity: "minor" | "major" | "critical";
  /**
   * Its anomalies' earliest start, in the lines' own time.
   */
  started_at: string;
  /**
   * Its anomalies' latest end, in the lines' own time.
   */
  last_end_at: string;
  /**
   * When the detector raised its first anomaly, by the detector's clock.
   */
  detected_at: string;
  /**
   * When it opened, by the correlator's clock.
   */
  opened_at: string;
  /**
   * When it resolved, by the correlator's clock; null while open.
   */
  resolved_at: string | null;
  /**
   * The services its anomalies were about, in the order they first alerted.
   *
   * @minItems 1
   */
  services: [string, ...string[]];
  /**
   * Services with a minute of no lines that the model found unusual.
   */
  silent_services: string[];
  /**
   * Services with an unusual minute that had error lines.
   */
  error_services: string[];
  /**
   * Its anomalous service-minutes.
   */
  windows: number;
  /**
   * Its anomalous requests.
   */
  traces: number;
}
