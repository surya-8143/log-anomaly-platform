"""Every run of the retraining, for everyone to read (task 12.3, ADR 0108).

What the exam said of each new version is a model event (``logad.model_events``). A run that
trained nothing, or failed, has none, and only its log knew of it. So each run is a row of
``detector.retrainings``, which the dashboard shows: who asked for it, when it ran, and

==========  ==================================================================================
Status      Meaning
==========  ==================================================================================
running     it is at work, or was cut off: the next run finds that out
trained     both models were trained; `results` says how each one's exam went
nothing     too little data, which `detail` names. An answer, not a failure
failed      `detail` says why
==========  ==================================================================================

**An admin asks for a run** by the dashboard's button. The API may write to its own schema
only, and start nothing (ADR 0047, 0108). So it leaves a row in ``api.retraining_requests``,
and a timed job looks for one every few minutes (:func:`asked`). Any run that begins later
answers it, also the weekly one, and the row says which request it was.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from logad.shop import ExportError, UnreachableError, connect, has_table
from logad.training_data import NotEnoughDataError

if TYPE_CHECKING:
    import psycopg

By = Literal["schedule", "admin", "hand"]
Status = Literal["trained", "nothing", "failed"]
DETAIL_CHARS = 500  # as a model event's
RUNS, REQUESTS = "detector.retrainings", "api.retraining_requests"

# The newest request that no run has answered. Their numbers only grow.
WAITING_SQL = """
SELECT max(request_id) FROM api.retraining_requests
WHERE request_id > coalesce((SELECT max(request_id) FROM detector.retrainings), 0)
"""
CUT_OFF_SQL = """
UPDATE detector.retrainings SET status = 'failed', detail = 'it was cut off'
WHERE status = 'running'
"""
BEGIN_SQL = """
INSERT INTO detector.retrainings (asked_by, request_id, started_at, status, results)
VALUES (%s, %s, %s, 'running', '[]') RETURNING run_id
"""
END_SQL = """
UPDATE detector.retrainings SET ended_at = %s, status = %s, detail = %s, results = %s
WHERE run_id = %s
"""


class NobodyAskedError(RuntimeError):
    """The run was for an admin's request, and there is none, or no more."""


@dataclass
class Run:
    """What a run has to tell when it ends well."""

    detail: str = ""
    results: list[dict[str, Any]] = field(default_factory=list)  # one for each model


def asked(database_url: str) -> bool:
    """Whether an admin's request waits for a run."""
    with connect(database_url) as connection:
        return _waiting(connection) is not None


def _waiting(connection: psycopg.Connection[Any]) -> int | None:
    if not (has_table(connection, REQUESTS) and has_table(connection, RUNS)):
        return None  # an API or a detector from before there were requests
    found = connection.execute(WAITING_SQL).fetchone()
    return None if found is None else found[0]


@contextmanager
def recorded(database_url: str, by: By) -> Iterator[Run]:
    """Stores the run that is the block, and how it ends. Call it while nobody else retrains
    (``logad.unattended.alone``): a run that is still at work then was cut off."""
    run_id = _begin(database_url, by)
    run = Run()
    try:
        yield run
    except BaseException as error:
        nothing = isinstance(error, NotEnoughDataError)
        with suppress(UnreachableError):  # then the first error matters more
            _end(database_url, run_id, "nothing" if nothing else "failed", Run(_said(error)))
        raise
    _end(database_url, run_id, "trained", run)


def _begin(database_url: str, by: By) -> int:
    with connect(database_url) as connection:
        if not has_table(connection, RUNS):
            raise ExportError(
                f"platform-db has no {RUNS}: start the detector"
                " (`task up PROFILES=pipeline,ml,detector`), which makes it"
            )
        request = _waiting(connection)
        if by == "admin" and request is None:  # a run that was at work until now answered it
            raise NobodyAskedError("nobody asked for a retraining")
        connection.execute(CUT_OFF_SQL)
        (run_id,) = connection.execute(BEGIN_SQL, (by, request, datetime.now(UTC))).fetchall()[0]
        return int(run_id)


def _end(database_url: str, run_id: int, status: Status, run: Run) -> None:
    from psycopg.types.json import Jsonb

    values = (datetime.now(UTC), status, run.detail[:DETAIL_CHARS], Jsonb(run.results), run_id)
    with connect(database_url) as connection:
        connection.execute(END_SQL, values)


def _said(error: BaseException) -> str:
    """Our own errors say what a reader needs, and never a password. Of others, only the kind:
    everyone who may sign in can read this."""
    if type(error).__module__.startswith("logad."):
        return str(error)
    return f"{type(error).__name__}: the run's own log says more"
