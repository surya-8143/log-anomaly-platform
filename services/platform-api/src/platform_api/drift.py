"""Drift (ADR 0067): is the shop moving away from what its models learned?

**GET /api/drift/scores:** each service's scores against its alert line, over a span in
bins: the week up to the newest scored minute unless asked, at most 90 days.

- **A score is read as a share of its threshold** (score ÷ threshold: 1 is the alert line),
  so the minutes of versions with other thresholds compare.
- **Only normal minutes count:** those outside every chaos fault's span (ADR 0043,
  ground_truth.py), as logad chaos-eval counts false alarms. A minute alerting there is a
  false alarm, or a problem chaos did not cause. The minutes left out are counted.
- **A bin** has its counted minutes' median, 95th percentile (interpolated, as Postgres's
  percentile_cont) and highest share, how many of them alerted, and the model versions that
  scored its minutes.
- **Bins are whole hours, or whole 3, 6 or 12 hours, or days:** the shortest that keeps the
  span to MAX_BINS. They start on the reader's clock (`offset_min`, its offset from UTC):
  `since` moves back to the start of its bin.

The mix of the lines against the training data's is the detector's to measure, and its alerts
are Prometheus' (ADR 0103): both have to work without knowing what was a fault.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, distinct, func, literal, select

from platform_api.auth import Needs, signed_in
from platform_api.config import PREFIX
from platform_api.ground_truth import meets_fault
from platform_api.reading import Since, Until, Utc, span
from platform_api.sources import faults, window_scores

router = APIRouter(prefix=PREFIX, tags=["models"], dependencies=[Depends(signed_in)])

DEFAULT_SPAN = timedelta(days=7)
LONGEST_SPAN = timedelta(days=90)
MAX_BINS = 168  # a week of hours
STEPS = tuple(timedelta(hours=h) for h in (1, 3, 6, 12, 24))  # each divides a day
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

OffsetMin = Annotated[
    int,
    Query(
        ge=-12 * 60,
        le=14 * 60,
        description="The reader's offset from UTC in minutes (330 in India): bins start on"
        " its whole hours and days",
    ),
]


class SpreadBin(BaseModel):
    start_at: Utc
    service: str
    minutes: int = Field(description="Its minutes outside every chaos fault's span")
    left_out: int = Field(description="Its minutes in a fault's span, not counted")
    median: float | None = Field(
        description="Score ÷ threshold (1: the alert line) of its counted minutes; null: none"
    )
    p95: float | None = Field(description="Their 95th percentile, interpolated")
    highest: float | None
    alerts: int = Field(description="Its counted minutes at or above the alert line")
    versions: list[int] = Field(description="The model versions that scored its minutes")


class ScoreDrift(BaseModel):
    since: Utc = Field(description="The first bin's start")
    until: Utc
    step_s: int = Field(description="A bin's length")
    items: list[SpreadBin] = Field(description="By start, then service")


@router.get("/drift/scores")
def score_drift(
    needs: Needs, since: Since = None, until: Until = None, offset_min: OffsetMin = 0
) -> ScoreDrift:
    with needs.engine.connect() as connection:
        newest: datetime | None = connection.scalar(select(func.max(window_scores.c.end_at)))
        since, until = span(
            since, until, end=newest or needs.now(), default=DEFAULT_SPAN, longest=LONGEST_SPAN
        )
        step = _step(until - since)
        since = _bin_start(since, step, timedelta(minutes=offset_min))
        in_fault = (
            select(faults.c.id)
            .where(meets_fault(window_scores.c.start_at, window_scores.c.end_at, window=True))
            .exists()
        )
        minutes = (
            select(
                func.date_bin(
                    literal(step), window_scores.c.start_at, literal(since), type_=DateTime(True)
                ).label("start_at"),
                window_scores.c.service,
                window_scores.c.alert,
                window_scores.c.model_version,
                (window_scores.c.score / func.nullif(window_scores.c.threshold, 0)).label("share"),
                in_fault.label("in_fault"),
            )
            .where(window_scores.c.start_at >= since, window_scores.c.start_at < until)
            .subquery()
        )
        counted = ~minutes.c.in_fault
        share = minutes.c.share
        query = (
            select(
                minutes.c.start_at,
                minutes.c.service,
                func.count().filter(counted).label("minutes"),
                func.count().filter(minutes.c.in_fault).label("left_out"),
                func.percentile_cont(0.5).within_group(share).filter(counted).label("median"),
                func.percentile_cont(0.95).within_group(share).filter(counted).label("p95"),
                func.max(share).filter(counted).label("highest"),
                func.count().filter(counted & minutes.c.alert).label("alerts"),
                func.array_agg(distinct(minutes.c.model_version)).label("versions"),
            )
            .group_by(minutes.c.start_at, minutes.c.service)
            .order_by(minutes.c.start_at, minutes.c.service)
        )
        rows = connection.execute(query).mappings().all()
    return ScoreDrift(
        since=since,
        until=until,
        step_s=int(step.total_seconds()),
        items=[
            SpreadBin.model_validate(
                {**row, "versions": sorted(v for v in row["versions"] if v is not None)}
            )
            for row in rows
        ],
    )


def _step(length: timedelta) -> timedelta:
    """The shortest of STEPS that keeps a span of `length` to MAX_BINS bins."""
    return next((step for step in STEPS if length <= step * MAX_BINS), STEPS[-1])


def _bin_start(time: datetime, step: timedelta, offset: timedelta) -> datetime:
    """The start of the bin that holds `time`, on the whole steps of a clock `offset` ahead
    of UTC: each step divides a day, so a day's bins start at that clock's midnight."""
    epoch = _EPOCH - offset  # midnight on that clock
    return epoch + (time - epoch) // step * step
