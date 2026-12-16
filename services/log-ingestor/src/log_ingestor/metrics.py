"""The ingestor's Prometheus metrics, served on :METRICS_PORT/metrics.

Logs per second is `rate(ingestor_records_total[1m])`.
"""

from prometheus_client import Counter, Gauge, Histogram

RECORDS = Counter(
    "ingestor_records_total", "Log records read from logs.raw, per service", ["service"]
)
REJECTED_RECORDS = Counter(
    "ingestor_rejected_records_total",
    "Log records skipped because they could not be read (no time, wrong shape)",
)
REJECTED_MESSAGES = Counter(
    "ingestor_rejected_messages_total", "Kafka messages skipped because they are not OTLP JSON"
)
STORED = Counter(
    "ingestor_events_stored_total",
    "Events stored in Postgres; lines read again after a restart are not counted twice",
)
TEMPLATES_CREATED = Counter("ingestor_templates_created_total", "New templates found by Drain3")
CONTRACT_VIOLATIONS = Counter(
    "ingestor_contract_violations_total",
    "Events stored but not passed on to logs.parsed because they break its contract (a bug)",
)
PARSE_SECONDS = Histogram(
    "ingestor_parse_seconds",
    "Time to find one record's template",
    buckets=(0.0001, 0.00025, 0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1),
)
BATCH_SECONDS = Histogram(
    "ingestor_batch_seconds",
    "Time for one batch: parse, store, pass on to logs.parsed, mark as read",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
CONSUMER_LAG = Gauge(
    "ingestor_consumer_lag_messages",
    "Kafka messages in logs.raw not read yet, per partition (each holds many records)",
    ["partition"],
)
