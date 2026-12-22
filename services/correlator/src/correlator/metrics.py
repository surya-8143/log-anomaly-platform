"""The correlator's Prometheus metrics, served on :METRICS_PORT/metrics (ADR 0041).

How far behind the shop's real time the incidents are:
``time() - correlator_judged_until_timestamp_seconds`` (the detector's lag included).
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

from correlator.correlate import EVENT_KINDS, SEVERITIES, Changes, Correlator

ANOMALIES = Counter(
    "correlator_anomalies_total", "Anomalies taken into incidents, by kind (window, trace)",
    ["kind"],
)  # fmt: skip
DUPLICATES = Counter(
    "correlator_duplicate_anomalies_total",
    "Anomalies dropped: one with the same ID was taken before (the topic repeats some)",
)
INVALID_MESSAGES = Counter(
    "correlator_invalid_messages_total",
    "Messages of the anomalies topic skipped because they break their contract (a bug upstream)",
)
PROGRESS_MARKERS = Counter(
    "correlator_progress_markers_total", "The detector's progress markers read (ADR 0040)"
)
EVENTS = Counter(
    "correlator_incident_events_total",
    "What happened to incidents: opened, escalated (severity rose), resolved",
    ["kind"],
)
OPEN_INCIDENTS = Gauge(
    "correlator_open_incidents", "Incidents open now (0 or 1), by severity", ["severity"]
)
JUDGED_UNTIL = Gauge(
    "correlator_judged_until_timestamp_seconds",
    "How far the detector has judged, by its latest progress marker (Unix time)",
)
CONSUMER_LAG = Gauge(
    "correlator_consumer_lag_messages",
    "Messages in the anomalies topic (anomalies and progress markers) not marked as read yet",
    ["partition"],
)
NOTIFICATIONS = Counter(
    "correlator_notifications_total",
    "Incident events the Discord notifier handled: sent, expired (too old to send),"
    " rejected (Discord refused their message)",
    ["outcome"],
)
DISCORD_REQUESTS = Counter(
    "correlator_discord_requests_total",
    "Requests to the Discord webhook: sent, rate_limited (429), refused (401, 403, 404),"
    " rejected (other 4xx), failed (not reached, or 5xx)",
    ["result"],
)
LIVE_EVENTS = Counter(
    "correlator_live_events_total",
    "Incident events sent to events.live and confirmed by it (a repeat after a crash counts again)",
)
NOTIFIER_STOPPED = Gauge(
    "correlator_notifier_stopped",
    "1 once Discord refused the webhook (deleted, or a wrong URL): nothing more is sent",
)
BATCH_SECONDS = Histogram(
    "correlator_batch_seconds",
    "Time for one batch: correlate, store, mark as read",
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

for _event in EVENT_KINDS:  # every series from the start, at 0
    EVENTS.labels(kind=_event)
for _anomaly in ("window", "trace"):
    ANOMALIES.labels(kind=_anomaly)
for _outcome in ("sent", "expired", "rejected"):
    NOTIFICATIONS.labels(outcome=_outcome)


def changed(changes: Changes) -> None:
    for event in changes.events:
        EVENTS.labels(kind=event.kind).inc()


def state(correlator: Correlator) -> None:
    """The open incident and the detector's progress, as they are now."""
    incident = correlator.open
    for severity in SEVERITIES:
        OPEN_INCIDENTS.labels(severity=severity).set(
            int(incident is not None and incident.severity == severity)
        )
    if correlator.judged_until is not None:
        JUDGED_UNTIL.set(correlator.judged_until.timestamp())
