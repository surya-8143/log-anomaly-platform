"""Chaos (ADR 0054): the Chaos Lab's faults, listed for anyone signed in, started by the
admin at will and by the demo viewer now and then.

- **GET /api/chaos/scenarios:** chaos-controller's named faults, with their target and own
  length, and `next_start_at`: when this user may start one (null: now).
- **GET /api/chaos/faults:** every fault, the newest first, in keyset pages, from
  `chaos.faults`. Each has its ground truth: from `started_at` (in place) to `ended_at`
  (healed), the window the detector should have noticed. `started_by` is the role of
  whoever started it through the API; null: a campaign, or the controller's own API.
- **POST /api/chaos/faults:** start one. chaos-controller runs one fault at a time (409).
  - **An admin** starts any scenario, for any length up to an hour.
  - **A viewer**, the demo, starts a scenario at its own length (60 to 120 s; a length
    asked for is refused, 403), and all viewers together at most once in 10 minutes
    (429, with Retry-After). Recruiters trying the demo share one fault at a time, and
    the shop is never kept broken.
- **POST /api/chaos/faults/{fault_id}/stop:** heal it now; admins only.

Every start is recorded in `api.chaos_starts`, with who started it. The viewers' latest
row is what the limit counts: under a lock, so that two demo clicks at once cannot both
pass. A start the controller refuses records nothing, and costs the demo nothing.

A fault's times are to the millisecond, as chaos-controller answers them (chaos.faults
keeps microseconds): a fault reads the same in the answer that started it and in the list.
"""

import math
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import Connection, func, insert, select

from platform_api.auth import Needs, admin_only, signed_in
from platform_api.config import PREFIX
from platform_api.controller import ControllerError
from platform_api.reading import DEFAULT_LIMIT, Cursor, Limit, Utc, decode, page
from platform_api.sources import faults
from platform_api.store import chaos_starts
from platform_api.users import Role, User
from py_common.logs import get_logger

logger = get_logger()

router = APIRouter(prefix=f"{PREFIX}/chaos", tags=["chaos"])

DEMO_EVERY = timedelta(minutes=10)  # all viewers together
MAX_DURATION_S = 3_600  # chaos-controller's own limit
CHAOS_LOCK = 0x415049  # "API": held while a viewer's start is checked and recorded
FaultStatus = Literal["starting", "running", "ended", "stopped", "failed", "aborted"]
_AFTER = TypeAdapter(tuple[int])

SignedIn = Annotated[User, Depends(signed_in)]


def _to_ms(value: datetime) -> datetime:
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


Ms = Annotated[Utc, AfterValidator(_to_ms)]  # in UTC, to the millisecond


class Scenario(BaseModel):
    name: str
    target: str
    description: str
    duration_s: int = Field(description="Its own length")
    params: dict[str, Any]


class Scenarios(BaseModel):
    items: list[Scenario]
    next_start_at: Utc | None = Field(description="When you may start one; null: now")
    demo_every_s: int = Field(description="Viewers together start at most one this often")


class Fault(BaseModel):
    id: int
    scenario: str
    target: str
    params: dict[str, Any]
    duration_s: int
    requested_at: Ms
    started_at: Ms | None = Field(description="In place from here: the ground truth's start")
    planned_end: Ms | None
    ended_at: Ms | None = Field(description="Healed here: the ground truth's end")
    status: FaultStatus
    error: str | None
    campaign_id: int | None
    started_by: Role | None = Field(
        default=None, description="Who started it through the API; null: not through it"
    )


class FaultPage(BaseModel):
    items: list[Fault]
    next: str | None


class FaultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario: str = Field(min_length=1, max_length=32)
    duration_s: int | None = Field(
        default=None, ge=1, le=MAX_DURATION_S, description="Admins only; none: its own"
    )


@router.get("/scenarios", responses={503: {"description": "chaos-controller not reachable"}})
def list_scenarios(needs: Needs, user: SignedIn) -> Scenarios:
    try:
        found = needs.controller.scenarios()
    except ControllerError as exc:
        raise _failed(exc) from None
    with needs.engine.connect() as connection:
        next_start_at = _next_start(connection, user, needs.now())
    return Scenarios(
        items=[Scenario.model_validate(scenario) for scenario in found],
        next_start_at=next_start_at,
        demo_every_s=int(DEMO_EVERY.total_seconds()),
    )


@router.get("/faults", dependencies=[Depends(signed_in)])
def list_faults(
    needs: Needs,
    scenario: Annotated[str | None, Query(max_length=32)] = None,
    status: FaultStatus | None = None,
    cursor: Cursor = None,
    limit: Limit = DEFAULT_LIMIT,
) -> FaultPage:
    """The newest first."""
    query = (
        select(faults, chaos_starts.c.role.label("started_by"))
        .select_from(faults.outerjoin(chaos_starts, chaos_starts.c.fault_id == faults.c.id))
        .order_by(faults.c.id.desc())
        .limit(limit + 1)
    )
    if scenario is not None:
        query = query.where(faults.c.scenario == scenario)
    if status is not None:
        query = query.where(faults.c.status == status)
    if cursor is not None:
        (fault_id,) = decode(cursor, _AFTER)
        query = query.where(faults.c.id < fault_id)
    with needs.engine.connect() as connection:
        rows = connection.execute(query).mappings().all()
    found, after = page(rows, limit, lambda row: (row["id"],))
    return FaultPage(items=[Fault.model_validate(dict(row)) for row in found], next=after)


@router.post(
    "/faults",
    status_code=HTTPStatus.CREATED,
    responses={
        403: {"description": "A viewer asked for a length"},
        409: {"description": "Another fault is running"},
        429: {"description": "The demo started one less than 10 minutes ago"},
        503: {"description": "chaos-controller not reachable, or not set up"},
    },
)
def start_fault(request: FaultRequest, needs: Needs, user: SignedIn) -> Fault:
    limited = user.role != "admin"
    if limited and request.duration_s is not None:
        raise HTTPException(HTTPStatus.FORBIDDEN, "viewers start a scenario at its own length")
    now = needs.now()
    with needs.engine.begin() as connection:
        if limited:
            # Two demo clicks at once wait here for each other: the second sees the first.
            connection.execute(select(func.pg_advisory_xact_lock(CHAOS_LOCK)))
            next_start_at = _next_start(connection, user, now)
            if next_start_at is not None:
                wait_s = math.ceil((next_start_at - now).total_seconds())
                raise HTTPException(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    f"the demo starts one fault every 10 minutes: try again in {wait_s} s",
                    headers={"Retry-After": str(wait_s)},
                )
        try:
            fault = needs.controller.start(request.scenario, request.duration_s)
        except ControllerError as exc:
            raise _failed(exc) from None
        connection.execute(
            insert(chaos_starts).values(
                user_id=user.user_id,
                role=user.role,
                scenario=request.scenario,
                duration_s=request.duration_s,
                at=now,
                fault_id=fault["id"],
            )
        )
    logger.info(
        "fault started",
        user=user.username,
        role=user.role,
        scenario=request.scenario,
        fault=fault["id"],
    )
    return Fault.model_validate({**fault, "started_by": user.role})


@router.post(
    "/faults/{fault_id}/stop",
    responses={
        403: {"description": "Admins only"},
        404: {"description": "No such fault"},
        409: {"description": "Not running"},
        503: {"description": "chaos-controller not reachable, or not set up"},
    },
)
def stop_fault(
    needs: Needs,
    user: Annotated[User, Depends(admin_only)],
    fault_id: Annotated[int, Path(ge=1)],
) -> Fault:
    try:
        fault = needs.controller.stop(fault_id)
    except ControllerError as exc:
        raise _failed(exc) from None
    logger.info("fault stopped", user=user.username, fault=fault_id)
    with needs.engine.connect() as connection:
        started_by = connection.scalar(
            select(chaos_starts.c.role).where(chaos_starts.c.fault_id == fault_id)
        )
    return Fault.model_validate({**fault, "started_by": started_by})


def _next_start(connection: Connection, user: User, now: datetime) -> datetime | None:
    """When `user` may start a fault, if not now: viewers 10 minutes after any viewer's
    last start; admins always now."""
    if user.role == "admin":
        return None
    last: datetime | None = connection.scalar(
        select(func.max(chaos_starts.c.at)).where(chaos_starts.c.role == "viewer")
    )
    if last is None or last + DEMO_EVERY <= now:
        return None
    return last + DEMO_EVERY


def _failed(exc: ControllerError) -> HTTPException:
    if exc.status == HTTPStatus.SERVICE_UNAVAILABLE:
        logger.warning("chaos controller unavailable", reason=exc.reason)
    return HTTPException(exc.status, exc.message)
