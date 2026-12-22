"""The Overview page's data (ADR 0051): how each service is doing, now and over time.

- **GET /api/health:** the newest minute the detector scored, with every service's score,
  threshold and verdict in it (each minute in which anything was written, the detector
  scores every service it knows, a silent one too); the newest log line's time; and the
  open incident, if there is one.
- **GET /api/scores:** each service's scores over a span, for the chart with its threshold
  line: the hour up to the newest scored minute unless asked, at most 7 days. A long
  span comes in bins of several minutes, so that a chart gets at most 360 points per
  service. A bin has its minutes' highest score and threshold, whether any of them
  alerted, and their lines and errors added up.

Times are the lines' own, the ones the detector judges: a replayed day shows as that
day, not as today.
"""

import math
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, func, literal, select

from platform_api.auth import Needs, signed_in
from platform_api.config import PREFIX
from platform_api.incidents import Incident
from platform_api.reading import Since, Until, Utc, span
from platform_api.sources import incidents, log_events, window_scores

router = APIRouter(prefix=PREFIX, tags=["overview"], dependencies=[Depends(signed_in)])

DEFAULT_SPAN = timedelta(hours=1)
LONGEST_SPAN = timedelta(days=7)
MAX_POINTS = 360  # per service


class Minute(BaseModel):
    start_at: Utc
    end_at: Utc
    scored_at: Utc = Field(description="When the detector scored it, by its own clock")


class ServiceNow(BaseModel):
    service: str
    score: float
    threshold: float
    alert: bool = Field(description="score >= threshold")
    lines: int
    errors: int
    model_version: int | None = Field(description="null: the detector loaded it from a folder")


class Health(BaseModel):
    minute: Minute | None = Field(description="The newest minute scored; null: none yet")
    services: list[ServiceNow] = Field(description="Their scores in that minute, by name")
    latest_log_at: Utc | None = Field(description="The newest log line's time")
    open_incident: Incident | None


class ScoreBin(BaseModel):
    start_at: Utc
    service: str
    score: float = Field(description="Its minutes' highest")
    threshold: float = Field(description="Its minutes' highest")
    alert: bool = Field(description="Whether any of its minutes alerted")
    lines: int
    errors: int


class Scores(BaseModel):
    since: Utc
    until: Utc
    step_s: int = Field(description="Each bin's length in seconds: 60 or more")
    items: list[ScoreBin] = Field(description="By start, then by service")


@router.get("/health")
def health(needs: Needs) -> Health:
    newest = select(func.max(window_scores.c.start_at)).scalar_subquery()
    with needs.engine.connect() as connection:
        rows = (
            connection.execute(
                select(window_scores)
                .where(window_scores.c.start_at == newest)
                .order_by(window_scores.c.service)
            )
            .mappings()
            .all()
        )
        latest_log_at = connection.scalar(select(func.max(log_events.c.time)))
        open_incident = (
            connection.execute(select(incidents).where(incidents.c.status == "open"))
            .mappings()
            .first()
        )
    minute = None
    if rows:
        minute = Minute(
            start_at=rows[0]["start_at"],
            end_at=rows[0]["end_at"],
            scored_at=max(row["scored_at"] for row in rows),
        )
    return Health(
        minute=minute,
        services=[ServiceNow.model_validate(dict(row)) for row in rows],
        latest_log_at=latest_log_at,
        open_incident=None
        if open_incident is None
        else Incident.model_validate(dict(open_incident)),
    )


@router.get("/scores")
def scores(
    needs: Needs,
    since: Since = None,
    until: Until = None,
    service: Annotated[str | None, Query(max_length=64)] = None,
) -> Scores:
    with needs.engine.connect() as connection:
        newest: datetime | None = connection.scalar(select(func.max(window_scores.c.end_at)))
        end = newest or needs.now()
        since, until = span(since, until, end=end, default=DEFAULT_SPAN, longest=LONGEST_SPAN)
        step = _step(until - since)
        origin = since.replace(second=0, microsecond=0)
        start_at = func.date_bin(
            literal(step), window_scores.c.start_at, literal(origin), type_=DateTime(timezone=True)
        ).label("start_at")
        query = (
            select(
                start_at,
                window_scores.c.service,
                func.max(window_scores.c.score).label("score"),
                func.max(window_scores.c.threshold).label("threshold"),
                func.bool_or(window_scores.c.alert).label("alert"),
                func.sum(window_scores.c.lines).label("lines"),
                func.sum(window_scores.c.errors).label("errors"),
            )
            .where(window_scores.c.start_at >= since, window_scores.c.start_at < until)
            .group_by(start_at, window_scores.c.service)
            .order_by(start_at, window_scores.c.service)
        )
        if service is not None:
            query = query.where(window_scores.c.service == service)
        rows = connection.execute(query).mappings().all()
    return Scores(
        since=since,
        until=until,
        step_s=int(step.total_seconds()),
        items=[ScoreBin.model_validate(dict(row)) for row in rows],
    )


def _step(length: timedelta) -> timedelta:
    """Whole minutes, as few as keep a span of `length` to MAX_POINTS bins."""
    minutes = length / timedelta(minutes=1)
    return timedelta(minutes=max(1, math.ceil(minutes / MAX_POINTS)))
