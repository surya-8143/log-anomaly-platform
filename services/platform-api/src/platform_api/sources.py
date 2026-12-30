"""The other services' tables that the API reads, as their own migrations make them
(ADR 0051).

The API imports none of those services' code: the detector's would bring its model
runtime into the API's image. So the columns it reads are described here, for its
queries only. It never creates or changes these tables (its role could not), and
test_sources.py checks every column against the table its service defines, so a change
there fails a test here before it can fail a query.

- log-ingestor, schema `public`: **log_events** (one row per log line, partitioned by
  day), **log_counts** (how many lines each minute has, by service and template) and
  **log_templates** (the patterns its parser learned).
- the detector, schema `detector`: **window_scores** (every service's score each minute),
  **anomalies**, **model_events** (which model versions it ran, and from when), and
  **retrainings** (every run of the retraining, which `logad` writes).
- the correlator, schema `incidents`: **incidents**, the anomalies each one took
  (**incident_anomalies**), and what happened to it (**incident_events**).
- chaos-controller, schema `chaos`: **faults**, every fault it injected, with the window
  the detector should have noticed (the ground truth).
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

log_ingestor = MetaData()
detector = MetaData(schema="detector")
correlator = MetaData(schema="incidents")
chaos_controller = MetaData(schema="chaos")

log_events = Table(
    "log_events",
    log_ingestor,
    Column("time", DateTime(timezone=True), primary_key=True),
    Column("event_id", String(32), primary_key=True),
    Column("service", String(64), nullable=False),
    Column("severity", String(16)),
    Column("template_id", Integer, nullable=False),
    Column("message", Text, nullable=False),
    Column("attributes", JSONB, nullable=False),
    Column("trace_id", String(32)),
    Column("span_id", String(16)),
)
log_counts = Table(
    "log_counts",
    log_ingestor,
    Column("minute", DateTime(timezone=True), primary_key=True),
    Column("service", String(64), primary_key=True),
    Column("template_id", Integer, primary_key=True, autoincrement=False),
    Column("lines", Integer, nullable=False),
)
log_templates = Table(
    "log_templates",
    log_ingestor,
    Column("template_id", Integer, primary_key=True, autoincrement=False),
    Column("template", Text, nullable=False),
    Column("first_seen", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

window_scores = Table(
    "window_scores",
    detector,
    Column("start_at", DateTime(timezone=True), primary_key=True),
    Column("service", String(64), primary_key=True),
    Column("end_at", DateTime(timezone=True), nullable=False),
    Column("score", Float, nullable=False),
    Column("threshold", Float, nullable=False),
    Column("alert", Boolean, nullable=False),
    Column("lines", Integer, nullable=False),
    Column("errors", Integer, nullable=False),
    Column("model_version", Integer),
    Column("scored_at", DateTime(timezone=True), nullable=False),
)
anomalies = Table(
    "anomalies",
    detector,
    Column("anomaly_id", String(32), primary_key=True),
    Column("kind", String(8), nullable=False),
    Column("detected_at", DateTime(timezone=True), nullable=False),
    Column("start_at", DateTime(timezone=True), nullable=False),
    Column("end_at", DateTime(timezone=True), nullable=False),
    Column("services", ARRAY(String(64)), nullable=False),
    Column("trace_id", String(32)),
    Column("score", Float),
    Column("threshold", Float),
    Column("lines", Integer, nullable=False),
    Column("errors", Integer, nullable=False),
    Column("keys", JSONB),
    Column("unseen", JSONB, nullable=False),
    Column("model", String(32), nullable=False),
    Column("model_version", Integer),
)
model_events = Table(
    "model_events",
    detector,
    Column("event_id", BigInteger, primary_key=True),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("model", String(32), nullable=False),
    Column("kind", String(8), nullable=False),
    Column("version", Integer),
    Column("sha256", String(64)),
    Column("previous", Integer),
    Column("detail", Text),
)
retrainings = Table(
    "retrainings",
    detector,
    Column("run_id", BigInteger, primary_key=True),
    Column("asked_by", String(8), nullable=False),
    Column("request_id", BigInteger),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("ended_at", DateTime(timezone=True)),
    Column("status", String(8), nullable=False),
    Column("detail", Text),
    Column("results", JSONB, nullable=False),
)

incidents = Table(
    "incidents",
    correlator,
    Column("incident_id", String(32), primary_key=True),
    Column("status", String(8), nullable=False),
    Column("severity", String(8), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("last_end_at", DateTime(timezone=True), nullable=False),
    Column("detected_at", DateTime(timezone=True), nullable=False),
    Column("opened_at", DateTime(timezone=True), nullable=False),
    Column("resolved_at", DateTime(timezone=True)),
    Column("services", ARRAY(String(64)), nullable=False),
    Column("silent_services", ARRAY(String(64)), nullable=False),
    Column("error_services", ARRAY(String(64)), nullable=False),
    Column("windows", Integer, nullable=False),
    Column("traces", Integer, nullable=False),
    Column("unseen", JSONB, nullable=False),
    Column("sample_traces", ARRAY(String(32)), nullable=False),
)
incident_anomalies = Table(
    "incident_anomalies",
    correlator,
    Column("anomaly_id", String(32), primary_key=True),
    Column("incident_id", String(32), nullable=False),
    Column("kind", String(8), nullable=False),
    Column("start_at", DateTime(timezone=True), nullable=False),
    Column("end_at", DateTime(timezone=True), nullable=False),
    Column("services", ARRAY(String(64)), nullable=False),
    Column("trace_id", String(32)),
    Column("score", Float),
    Column("threshold", Float),
    Column("lines", Integer, nullable=False),
    Column("errors", Integer, nullable=False),
    Column("detected_at", DateTime(timezone=True), nullable=False),
    Column("joined_at", DateTime(timezone=True), nullable=False),
)
incident_events = Table(
    "incident_events",
    correlator,
    Column("event_id", BigInteger, primary_key=True),
    Column("incident_id", String(32), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("severity", String(8), nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("notification", String(16)),
)

faults = Table(
    "faults",
    chaos_controller,
    Column("id", BigInteger, primary_key=True),
    Column("scenario", String(32), nullable=False),
    Column("target", String(64), nullable=False),
    Column("params", JSONB, nullable=False),
    Column("duration_s", BigInteger, nullable=False),
    Column("requested_at", DateTime(timezone=True), nullable=False),
    Column("started_at", DateTime(timezone=True)),
    Column("planned_end", DateTime(timezone=True)),
    Column("ended_at", DateTime(timezone=True)),
    Column("status", String(16), nullable=False),
    Column("error", Text),
    Column("campaign_id", BigInteger),
)

ALL = (log_ingestor, detector, correlator, chaos_controller)
