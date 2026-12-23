"""The incidents the correlator opened (ADR 0051): GET /api/incidents, the newest first, and
GET /api/incidents/{incident_id}, with what the incident's page shows.

Its span is from its start to its last anomaly's end, both included, in the lines'
time. Its detail adds:

- **timeline:** what happened to it (opened, escalated, resolved), in order, and whether
  Discord was told (`notification`; null: not yet).
- **anomalies:** the anomalies it took, in their lines' time order: the first 200.
- **templates:** the templates its services wrote most in its span: the first 10.
- **sample_logs:** the lines of its sample traces (requests that were anomalies) in its
  span, in time order: the first 100.
- **error_logs:** its services' error and fatal lines in its span, in time order: the
  first 20.
- **faults:** its chaos ground truth (ADR 0066): the faults that one of its anomalies meets,
  by ADR 0043's rule, the oldest first. A fault's span runs from its injection to 120 s
  after it was healed; a window's end is excluded, a trace's last line included. Each
  says how many of its anomalies meet it, and when it took the first.
"""

from datetime import timedelta
from http import HTTPStatus
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import (
    ColumnElement,
    Connection,
    Executable,
    and_,
    func,
    or_,
    select,
    tuple_,
)

from platform_api import logs
from platform_api.anomalies import Kind, Unseen
from platform_api.auth import Needs, signed_in
from platform_api.chaos import Fault, Ms
from platform_api.config import PREFIX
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
# ADR 0043: a restart or a backlog outlasts a fault. logad chaos-eval has the same rule
# (DEFAULT_MARGIN_S, Signal.meets): a change here changes it there too (ADR 0066).
FAULT_MARGIN = timedelta(seconds=120)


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
        of_services = log_events.c.service.in_(row["services"])

        timeline = select(incident_events).where(incident_events.c.incident_id == incident_id)
        took = (
            select(incident_anomalies)
            .where(incident_anomalies.c.incident_id == incident_id)
            .order_by(incident_anomalies.c.start_at, incident_anomalies.c.anomaly_id)
            .limit(MAX_ANOMALIES)
        )
        lines = func.count().label("lines")
        most = (
            select(log_events.c.template_id, lines)
            .where(of_services, in_span)
            .group_by(log_events.c.template_id)
            .order_by(lines.desc(), log_events.c.template_id)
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
        errors = (
            select(*logs.COLUMNS)
            .where(of_services, log_events.c.severity.in_(ERRORS), in_span)
            .order_by(*logs.IN_ORDER)
            .limit(MAX_ERROR_LINES)
        )
        hits = (
            select(
                faults.c.id.label("fault_id"),
                func.count().label("signals"),
                func.min(incident_anomalies.c.joined_at).label("first_joined_at"),
            )
            .select_from(faults.join(incident_anomalies, _meets()))
            .where(incident_anomalies.c.incident_id == incident_id)
            .group_by(faults.c.id)
            .subquery()
        )
        matched = (
            select(
                faults,
                chaos_starts.c.role.label("started_by"),
                (faults.c.ended_at + FAULT_MARGIN).label("until"),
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


def _meets() -> ColumnElement[bool]:
    """Whether an anomaly's lines' time meets a fault's span (ADR 0043's rule): from its
    injection to FAULT_MARGIN after it was healed, or open while it is in place. A window's
    end is excluded, so the minute that ends as the fault starts is not a sign of it; a
    trace's last line is included. A fault never injected has no start: SQL's comparisons
    with null are never true, so it meets nothing."""
    anomaly, since = incident_anomalies, faults.c.started_at
    reaches = or_(
        and_(anomaly.c.kind == "window", anomaly.c.end_at > since),
        and_(anomaly.c.kind != "window", anomaly.c.end_at >= since),
    )
    before_end = or_(
        faults.c.ended_at.is_(None), anomaly.c.start_at <= faults.c.ended_at + FAULT_MARGIN
    )
    return and_(reaches, before_end)


def _all(connection: Connection, query: Executable) -> list[dict[str, Any]]:
    return [dict(found) for found in connection.execute(query).mappings()]
