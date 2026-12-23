"""The incidents the correlator opened (ADR 0051): GET /api/incidents, the newest first, and
GET /api/incidents/{incident_id}, with what the incident's page shows.

Its span is from its start to its last anomaly's end, both included, in the lines'
time. Its detail adds:

- **timeline:** what happened to it (opened, escalated, resolved), in order, and whether
  Discord was told (`notification`; null: not yet).
- **anomalies:** the anomalies it took, in their lines' time order: the first 200.
- **templates:** the templates its services wrote most in its span: the first 10. Counted
  from log-ingestor's counts per minute (counting.py, ADR 0077), not line by line.
- **sample_logs:** the lines of its sample traces (requests that were anomalies) in its
  span, in time order: the first 100.
- **error_logs:** its services' error and fatal lines in its span, in time order: the
  first 20. They come from log-ingestor's index of error lines (ADR 0077).
- **faults:** its chaos ground truth (ADR 0066): the faults that one of its anomalies meets,
  by ADR 0043's rule, the oldest first. A fault's span runs from its injection to 120 s
  after it was healed; a window's end is excluded, a trace's last line included. Each
  says how many of its anomalies meet it, and when it took the first.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import Connection, Executable, Select, and_, bindparam, func, select, tuple_

from platform_api import logs
from platform_api.anomalies import Kind, Unseen
from platform_api.auth import Needs, signed_in
from platform_api.chaos import Fault, Ms
from platform_api.config import PREFIX
from platform_api.counting import lines_by_template
from platform_api.ground_truth import anomaly_meets_fault, fault_until
from platform_api.logs import LogLine
from platform_api.reading import (
    DEFAULT_LIMIT,
    Cursor,
    Limit,
    Since,
    Until,
    Utc,
    check_order,
    decode,
    page,
)
from platform_api.sources import (
    faults,
    incident_anomalies,
    incident_events,
    incidents,
    log_events,
    log_templates,
)
from platform_api.store import chaos_starts

router = APIRouter(prefix=PREFIX, tags=["incidents"], dependencies=[Depends(signed_in)])

Status = Literal["open", "resolved"]
Severity = Literal["minor", "major", "critical"]
ERRORS = ("error", "fatal")
MAX_ANOMALIES = 200
MAX_TEMPLATES = 10
MAX_SAMPLE_LINES = 100
MAX_ERROR_LINES = 20
_AFTER = TypeAdapter(tuple[Utc, str])
# The severities written into the SQL as constants: log-ingestor's index of error lines
# (ix_log_events_errors) holds only these, and Postgres uses it only when it can see that
# a query asks for no others. Bound values show that to a plan made for them, but not to
# the generic plan Postgres may keep for a statement prepared and run again and again.
_IS_ERROR = log_events.c.severity.in_(
    bindparam("errors", list(ERRORS), expanding=True, literal_execute=True)
)
_MICROSECOND = timedelta(microseconds=1)  # the smallest step of a time, here as in Postgres


class Incident(BaseModel):
    incident_id: str = Field(description="Its first anomaly's ID")
    status: Status
    severity: Severity
    started_at: Utc = Field(description="Its anomalies' earliest start, in the lines' time")
    last_end_at: Utc = Field(description="Its anomalies' latest end, in the lines' time")
    detected_at: Utc = Field(description="When its first anomaly was found (detector's clock)")
    opened_at: Utc = Field(description="By the correlator's clock")
    resolved_at: Utc | None
    services: list[str] = Field(description="In the order they first alerted")
    silent_services: list[str]
    error_services: list[str]
    windows: int = Field(description="Anomalous service-minutes")
    traces: int = Field(description="Anomalous requests")


class IncidentPage(BaseModel):
    items: list[Incident]
    next: str | None


class TimelineEvent(BaseModel):
    kind: Literal["opened", "escalated", "resolved"]
    severity: Severity = Field(description="The incident's, when it happened")
    at: Utc = Field(description="By the correlator's clock")
    notification: Literal["sent", "expired", "rejected"] | None


class IncidentAnomaly(BaseModel):
    anomaly_id: str
    kind: Kind
    start_at: Utc
    end_at: Utc
    services: list[str]
    trace_id: str | None
    score: float | None
    threshold: float | None
    lines: int
    errors: int
    detected_at: Utc
    joined_at: Utc = Field(description="When the incident took it (correlator's clock)")


class TemplateCount(BaseModel):
    template_id: int
    template: str | None
    lines: int


class FaultMatch(Fault):
    until: Ms | None = Field(
        description="Its span ends here: 120 s after it was healed; null: still in place"
    )
    signals: int = Field(description="The incident's anomalies that meet its span")
    first_joined_at: Utc = Field(
        description="When the incident took the first of them (correlator's clock)"
    )


class IncidentDetail(Incident):
    unseen: list[Unseen] = Field(description="Keys training never saw, most lines first")
    sample_traces: list[str]
    timeline: list[TimelineEvent]
    anomalies: list[IncidentAnomaly]
    templates: list[TemplateCount]
    sample_logs: list[LogLine]
    error_logs: list[LogLine]
    faults: list[FaultMatch] = Field(description="Its chaos ground truth, the oldest first")


@router.get("/incidents")
def list_incidents(
    needs: Needs,
    status: Status | None = None,
    severity: Severity | None = None,
    service: Annotated[str | None, Query(max_length=64)] = None,
    since: Since = None,
    until: Until = None,
    cursor: Cursor = None,
    limit: Limit = DEFAULT_LIMIT,
) -> IncidentPage:
    """The newest first: by start, then by ID. `since` and `until` filter on the start."""
    check_order(since, until)
    query = (
        select(incidents)
        .order_by(incidents.c.started_at.desc(), incidents.c.incident_id.desc())
        .limit(limit + 1)
    )
    if status is not None:
        query = query.where(incidents.c.status == status)
    if severity is not None:
        query = query.where(incidents.c.severity == severity)
    if service is not None:
        query = query.where(incidents.c.services.contains([service]))
    if since is not None:
        query = query.where(incidents.c.started_at >= since)
    if until is not None:
        query = query.where(incidents.c.started_at < until)
    if cursor is not None:
        started_at, incident_id = decode(cursor, _AFTER)
        query = query.where(
            tuple_(incidents.c.started_at, incidents.c.incident_id)
            < tuple_(started_at, incident_id)
        )
    with needs.engine.connect() as connection:
        rows = connection.execute(query).mappings().all()
    found, after = page(rows, limit, lambda row: (row["started_at"], row["incident_id"]))
    return IncidentPage(items=[Incident.model_validate(dict(row)) for row in found], next=after)


@router.get("/incidents/{incident_id}", responses={404: {"description": "No such incident"}})
def incident(needs: Needs, incident_id: Annotated[str, Path(max_length=32)]) -> IncidentDetail:
    with needs.engine.connect() as connection:
        row = (
            connection.execute(select(incidents).where(incidents.c.incident_id == incident_id))
            .mappings()
            .first()
        )
        if row is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, "no such incident")
        in_span = and_(
            log_events.c.time >= row["started_at"], log_events.c.time <= row["last_end_at"]
        )

        timeline = select(incident_events).where(incident_events.c.incident_id == incident_id)
        took = (
            select(incident_anomalies)
            .where(incident_anomalies.c.incident_id == incident_id)
            .order_by(incident_anomalies.c.start_at, incident_anomalies.c.anomaly_id)
            .limit(MAX_ANOMALIES)
        )
        # Its span includes its last end: [start, last end + 1 µs).
        counted = lines_by_template(
            row["started_at"], row["last_end_at"] + _MICROSECOND, services=row["services"]
        )
        most = (
            counted.order_by(
                counted.selected_columns.lines.desc(), counted.selected_columns.template_id
            )
            .limit(MAX_TEMPLATES)
            .subquery()
        )
        templates = (
            select(most.c.template_id, log_templates.c.template, most.c.lines)
            .select_from(
                most.outerjoin(log_templates, log_templates.c.template_id == most.c.template_id)
            )
            .order_by(most.c.lines.desc(), most.c.template_id)
        )
        samples = (
            select(*logs.COLUMNS)
            .where(log_events.c.trace_id.in_(row["sample_traces"]), in_span)
            .order_by(*logs.IN_ORDER)
            .limit(MAX_SAMPLE_LINES)
        )
        errors = error_lines(row["services"], row["started_at"], row["last_end_at"])
        hits = (
            select(
                faults.c.id.label("fault_id"),
                func.count().label("signals"),
                func.min(incident_anomalies.c.joined_at).label("first_joined_at"),
            )
            .select_from(faults.join(incident_anomalies, anomaly_meets_fault()))
            .where(incident_anomalies.c.incident_id == incident_id)
            .group_by(faults.c.id)
            .subquery()
        )
        matched = (
            select(
                faults,
                chaos_starts.c.role.label("started_by"),
                fault_until().label("until"),
                hits.c.signals,
                hits.c.first_joined_at,
            )
            .select_from(
                faults.join(hits, hits.c.fault_id == faults.c.id).outerjoin(
                    chaos_starts, chaos_starts.c.fault_id == faults.c.id
                )
            )
            .order_by(faults.c.id)
        )
        return IncidentDetail.model_validate(
            {
                **row,
                "timeline": _all(connection, timeline.order_by(incident_events.c.event_id)),
                "anomalies": _all(connection, took),
                "templates": _all(connection, templates),
                "sample_logs": _all(connection, samples),
                "error_logs": _all(connection, errors),
                "faults": _all(connection, matched),
            }
        )


def error_lines(services: Sequence[str], start: datetime, last_end: datetime) -> Select[Any]:
    """The services' error and fatal lines from `start` to `last_end`, both included, in
    time order: the first MAX_ERROR_LINES."""
    return (
        select(*logs.COLUMNS)
        .where(
            log_events.c.service.in_(services),
            _IS_ERROR,
            log_events.c.time >= start,
            log_events.c.time <= last_end,
        )
        .order_by(*logs.IN_ORDER)
        .limit(MAX_ERROR_LINES)
    )


def _all(connection: Connection, query: Executable) -> list[dict[str, Any]]:
    return [dict(found) for found in connection.execute(query).mappings()]
