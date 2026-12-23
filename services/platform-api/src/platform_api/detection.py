"""A fault's detection (ADR 0068): GET /api/chaos/faults/{fault_id}, what the Chaos Lab
watches after a fault starts.

The fault, as GET /api/chaos/faults lists it, with:

- **until:** where its span ends, 120 s after it was healed; null while it is in place
  (ADR 0043).
- **incidents:** the incidents that took a sign of it: an anomaly whose lines' time meets
  its span, by ADR 0043's rule (ground_truth.py). The first to take one first. A sign the
  detector found that no incident took is not a detection: what the platform tells its
  people is the incident.
- **time_to_detect_s:** from its injection to the first sign an incident took
  (`first_joined_at`, the correlator's clock), as logad chaos-eval measures it.
- **judged_until:** how far, in the lines' time, the detector has scored a minute.
- **judged_minutes:** the minutes it scored that meet the fault's span, every service's.
- **verdict:**
  - `starting`: not injected yet; `failed`: never injected (failed, aborted).
  - `detected`: an incident took a sign of it.
  - `missed`: none did, and the detector has judged a whole minute past its span: a
    sign of its last minute would have been found and taken by now.
  - `unjudged`: the same, but the detector scored none of its span's minutes: it was not
    running then (the faults of the chaos tests before Phase 5). Not a miss.
  - `watching`: none of these yet.
- **checked_at:** the API's clock, so that a page can set its own against it.

A separate module from chaos.py, which incidents.py imports (its Fault): this one reads the
incidents' tables.
"""

from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field
from sqlalchemy import RowMapping, func, select

from platform_api.auth import Needs, signed_in
from platform_api.chaos import Fault, Ms
from platform_api.config import PREFIX
from platform_api.ground_truth import anomaly_meets_fault, fault_until, meets_fault
from platform_api.incidents import Severity, Status
from platform_api.reading import Utc
from platform_api.sources import faults, incident_anomalies, incidents, window_scores
from platform_api.store import chaos_starts

router = APIRouter(prefix=f"{PREFIX}/chaos", tags=["chaos"], dependencies=[Depends(signed_in)])

JUDGED_PAST = timedelta(minutes=1)  # past a span's end, before a fault is missed
MAX_INCIDENTS = 100
Verdict = Literal["starting", "watching", "detected", "missed", "unjudged", "failed"]


class TookIt(BaseModel):
    incident_id: str
    status: Status
    severity: Severity
    signals: int = Field(description="Its anomalies that meet the fault's span")
    first_detected_at: Utc = Field(description="When the detector found the first of them")
    first_joined_at: Utc = Field(description="When the incident took the first of them")


class FaultDetail(Fault):
    until: Ms | None = Field(
        description="Its span ends here: 120 s after it was healed; null: still in place"
    )
    incidents: list[TookIt] = Field(description="The incidents that took a sign of it")
    first_detected_at: Utc | None = Field(description="The first sign an incident took, found")
    first_joined_at: Utc | None = Field(description="... and taken: the detection")
    time_to_detect_s: float | None = Field(description="From its injection to the detection")
    judged_until: Utc | None = Field(description="How far the detector has scored, all told")
    judged_minutes: int = Field(description="Its scored minutes in the fault's span, all told")
    verdict: Verdict
    checked_at: Utc = Field(description="The API's clock, when it answered")


@router.get("/faults/{fault_id}", responses={404: {"description": "No such fault"}})
def fault(needs: Needs, fault_id: Annotated[int, Path(ge=1)]) -> FaultDetail:
    checked_at = needs.now()
    one = (
        select(faults, chaos_starts.c.role.label("started_by"), fault_until().label("until"))
        .select_from(faults.outerjoin(chaos_starts, chaos_starts.c.fault_id == faults.c.id))
        .where(faults.c.id == fault_id)
    )
    took = (
        select(
            incident_anomalies.c.incident_id,
            func.count().label("signals"),
            func.min(incident_anomalies.c.detected_at).label("first_detected_at"),
            func.min(incident_anomalies.c.joined_at).label("first_joined_at"),
        )
        .select_from(faults.join(incident_anomalies, anomaly_meets_fault()))
        .where(faults.c.id == fault_id)
        .group_by(incident_anomalies.c.incident_id)
        .subquery()
    )
    named = (
        select(took, incidents.c.status, incidents.c.severity)
        .select_from(took.join(incidents, incidents.c.incident_id == took.c.incident_id))
        .order_by(took.c.first_joined_at, took.c.incident_id)
        .limit(MAX_INCIDENTS)
    )
    firsts = select(func.min(took.c.first_detected_at), func.min(took.c.first_joined_at))
    in_span = meets_fault(window_scores.c.start_at, window_scores.c.end_at, window=True)
    scored = (
        select(func.count())
        .select_from(faults.join(window_scores, in_span))
        .where(faults.c.id == fault_id)
    )
    with needs.engine.connect() as connection:
        row = connection.execute(one).mappings().first()
        if row is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, "no such fault")
        found = [dict(each) for each in connection.execute(named).mappings()]
        first_detected_at, first_joined_at = connection.execute(firsts).one()
        judged_until: datetime | None = connection.scalar(select(func.max(window_scores.c.end_at)))
        judged_minutes: int = connection.scalar(scored) or 0
    started_at: datetime | None = row["started_at"]
    took_s = None
    if first_joined_at is not None and started_at is not None:
        took_s = round((first_joined_at - started_at).total_seconds(), 3)
    return FaultDetail.model_validate(
        {
            **row,
            "incidents": found,
            "first_detected_at": first_detected_at,
            "first_joined_at": first_joined_at,
            "time_to_detect_s": took_s,
            "judged_until": judged_until,
            "judged_minutes": judged_minutes,
            "verdict": _verdict(row, first_joined_at, judged_until, judged_minutes),
            "checked_at": checked_at,
        }
    )


def _verdict(
    row: RowMapping,
    first_joined_at: datetime | None,
    judged_until: datetime | None,
    judged_minutes: int,
) -> Verdict:
    if first_joined_at is not None:
        return "detected"
    if row["started_at"] is None:
        return "starting" if row["status"] == "starting" else "failed"
    until: datetime | None = row["until"]
    if until is not None and judged_until is not None and judged_until >= until + JUDGED_PAST:
        return "missed" if judged_minutes > 0 else "unjudged"
    return "watching"
