"""The retraining's history, and an admin's wish for one now (ADR 0108).

- **GET /api/retrainings:** every run of the retraining, the newest first, in keyset pages:
  who asked for it (the weekly schedule, an admin here, or somebody at a keyboard), and what
  came of it: each model's exam, or why nothing was trained. With `waiting`, a request that no
  run has answered yet.
- **POST /api/retrainings** (admins): asks for a run. The API starts nothing itself: it faces
  the internet, and would need the right to run programs in the cluster. It stores the
  request, and a timed job there looks for one every five minutes. One may wait at a time (409).

The runs are `logad`'s, in the detector's schema (logad/runs.py). A run that was cut off, as by
a restart of the machine, is still "running" there until the next one: here it has failed once
it is older than any run may get.
"""

from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import Connection, func, insert, select

from platform_api.auth import Needs, admin_only, signed_in
from platform_api.config import PREFIX
from platform_api.reading import DEFAULT_LIMIT, Cursor, Limit, Utc, decode, page
from platform_api.sources import retrainings
from platform_api.store import retraining_requests
from platform_api.users import User
from py_common.logs import get_logger

logger = get_logger()

router = APIRouter(prefix=f"{PREFIX}/retrainings", tags=["models"])

LONGEST = timedelta(minutes=30)  # the job's own limit (the chart `retraining`)
CUT_OFF = "it was cut off"
RETRAINING_LOCK = 0x524554  # "RET": held while a request is checked and stored
_AFTER = TypeAdapter(tuple[int])


class ModelResult(BaseModel):
    model: str
    version: int | None = Field(description="The new version in MLflow")
    champion_version: int | None = Field(description="The one it had to beat")
    passed: bool = Field(description="Passed its exam, and went on trial beside the champion")
    why: str


class Retraining(BaseModel):
    run_id: int
    asked_by: Literal["schedule", "admin", "hand"]
    started_at: Utc
    ended_at: Utc | None = Field(description="null: at work, or cut off")
    status: Literal["running", "trained", "nothing", "failed"] = Field(
        description="nothing: too little to learn from, which is no failure"
    )
    detail: str | None = Field(description="What it was trained on, or why it was not")
    results: list[ModelResult] = Field(description="trained: how each model's exam went")


class RetrainingRequest(BaseModel):
    request_id: int
    at: Utc


class RetrainingPage(BaseModel):
    items: list[Retraining]
    next: str | None
    waiting: RetrainingRequest | None = Field(description="Asked for, and not begun yet")


@router.get("", dependencies=[Depends(signed_in)])
def list_retrainings(
    needs: Needs, cursor: Cursor = None, limit: Limit = DEFAULT_LIMIT
) -> RetrainingPage:
    """The newest first."""
    query = select(retrainings).order_by(retrainings.c.run_id.desc()).limit(limit + 1)
    if cursor is not None:
        (run_id,) = decode(cursor, _AFTER)
        query = query.where(retrainings.c.run_id < run_id)
    with needs.engine.connect() as connection:
        rows = connection.execute(query).mappings().all()
        waiting = _waiting(connection)
    found, after = page(rows, limit, lambda row: (row["run_id"],))
    now = needs.now()
    items = [_seen(Retraining.model_validate(dict(row)), now) for row in found]
    return RetrainingPage(items=items, next=after, waiting=waiting)


@router.post(
    "",
    status_code=HTTPStatus.ACCEPTED,
    responses={
        403: {"description": "Admins only"},
        409: {"description": "One is asked for already"},
    },
)
def ask_for_retraining(
    needs: Needs, user: Annotated[User, Depends(admin_only)]
) -> RetrainingRequest:
    now = needs.now()
    with needs.engine.begin() as connection:
        # Two clicks at once wait here for each other: the second sees the first.
        connection.execute(select(func.pg_advisory_xact_lock(RETRAINING_LOCK)))
        if _waiting(connection) is not None:
            raise HTTPException(HTTPStatus.CONFLICT, "a retraining is asked for already")
        request_id: int = connection.execute(
            insert(retraining_requests)
            .values(user_id=user.user_id, at=now)
            .returning(retraining_requests.c.request_id)
        ).scalar_one()
    logger.info("retraining asked for", user=user.username, request=request_id)
    return RetrainingRequest(request_id=request_id, at=now)


def _waiting(connection: Connection) -> RetrainingRequest | None:
    """The newest request that no run has answered: every run answers those before it."""
    answered = select(func.coalesce(func.max(retrainings.c.request_id), 0)).scalar_subquery()
    row = (
        connection.execute(
            select(retraining_requests.c.request_id, retraining_requests.c.at)
            .where(retraining_requests.c.request_id > answered)
            .order_by(retraining_requests.c.request_id.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    return None if row is None else RetrainingRequest.model_validate(dict(row))


def _seen(run: Retraining, now: datetime) -> Retraining:
    if run.status == "running" and run.started_at + LONGEST < now:
        return run.model_copy(update={"status": "failed", "detail": CUT_OFF})
    return run
