"""The anomalies the detector found (ADR 0051): GET /api/anomalies, the newest first (by their
lines' time), filtered by service, kind and span."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import select, tuple_

from platform_api.auth import Needs, signed_in
from platform_api.config import PREFIX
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
from platform_api.sources import anomalies

router = APIRouter(prefix=PREFIX, tags=["anomalies"], dependencies=[Depends(signed_in)])

Kind = Literal["window", "trace"]
_AFTER = TypeAdapter(tuple[Utc, str])


class Unseen(BaseModel):
    key: str
    lines: int


class Anomaly(BaseModel):
    """contracts/anomalies.schema.json says what each field holds."""

    anomaly_id: str
    kind: Kind
    detected_at: Utc = Field(description="By the detector's clock")
    start_at: Utc = Field(description="In the lines' time")
    end_at: Utc
    services: list[str]
    trace_id: str | None
    score: float | None
    threshold: float | None
    lines: int
    errors: int
    keys: list[str] | None
    unseen: list[Unseen]
    model: str
    model_version: int | None


class AnomalyPage(BaseModel):
    items: list[Anomaly]
    next: str | None


@router.get("/anomalies")
def list_anomalies(
    needs: Needs,
    service: Annotated[str | None, Query(max_length=64)] = None,
    kind: Kind | None = None,
    since: Since = None,
    until: Until = None,
    cursor: Cursor = None,
    limit: Limit = DEFAULT_LIMIT,
) -> AnomalyPage:
    """The newest first: by start, then by ID. `since` and `until` filter on the start."""
    check_order(since, until)
    query = (
        select(anomalies)
        .order_by(anomalies.c.start_at.desc(), anomalies.c.anomaly_id.desc())
        .limit(limit + 1)
    )
    if service is not None:
        query = query.where(anomalies.c.services.contains([service]))
    if kind is not None:
        query = query.where(anomalies.c.kind == kind)
    if since is not None:
        query = query.where(anomalies.c.start_at >= since)
    if until is not None:
        query = query.where(anomalies.c.start_at < until)
    if cursor is not None:
        start_at, anomaly_id = decode(cursor, _AFTER)
        query = query.where(
            tuple_(anomalies.c.start_at, anomalies.c.anomaly_id) < tuple_(start_at, anomaly_id)
        )
    with needs.engine.connect() as connection:
        rows = connection.execute(query).mappings().all()
    found, after = page(rows, limit, lambda row: (row["start_at"], row["anomaly_id"]))
    return AnomalyPage(items=[Anomaly.model_validate(dict(row)) for row in found], next=after)
