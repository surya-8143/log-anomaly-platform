"""The ground truth, in platform-db: one row per fault, with when it really started and
ended. The detector's evaluation (task 5.6) compares its incidents with these windows.

The tables live in their own schema, `chaos`, beside log-ingestor's: each service migrates
only its own schema (its Alembic version table is there too).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Engine,
    Identity,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB

SCHEMA = "chaos"

# How a fault's row ends:
#   running   injected; it lasts until its planned end
#   ended     healed at its planned end
#   stopped   healed early, on request (or because the controller was stopped)
#   failed    it could not be injected, or failed while it ran; `error` says why
#   aborted   the controller died while it ran; healed when it started again
Status = Literal["starting", "running", "ended", "stopped", "failed", "aborted"]
STATUSES = ("starting", "running", "ended", "stopped", "failed", "aborted")

metadata = MetaData(
    schema=SCHEMA,
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "pk": "pk_%(table_name)s",
    },
)

faults = Table(
    "faults",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("scenario", String(32), nullable=False),
    Column("target", String(64), nullable=False),
    Column("params", JSONB, nullable=False),
    Column("duration_s", BigInteger, nullable=False),
    Column("requested_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    # The window the detector should have noticed: from the moment the fault was in place
    # to the moment it was healed. Null if it never got that far.
    Column("started_at", DateTime(timezone=True)),
    Column("planned_end", DateTime(timezone=True)),
    Column("ended_at", DateTime(timezone=True)),
    Column("status", String(16), nullable=False),
    Column("error", Text),
    CheckConstraint(f"status IN {STATUSES}", name="status"),
)


@dataclass(frozen=True)
class Fault:
    """One row of chaos.faults."""

    id: int
    scenario: str
    target: str
    params: dict[str, Any]
    duration_s: int
    requested_at: datetime
    started_at: datetime | None
    planned_end: datetime | None
    ended_at: datetime | None
    status: Status
    error: str | None

    def as_json(self) -> dict[str, Any]:
        def iso(value: datetime | None) -> str | None:
            return None if value is None else value.isoformat(timespec="milliseconds")

        return {
            "id": self.id,
            "scenario": self.scenario,
            "target": self.target,
            "params": self.params,
            "duration_s": self.duration_s,
            "requested_at": iso(self.requested_at),
            "started_at": iso(self.started_at),
            "planned_end": iso(self.planned_end),
            "ended_at": iso(self.ended_at),
            "status": self.status,
            "error": self.error,
        }


class Store:
    """Synchronous (the runner calls it in a thread): a few rows per fault, no hurry."""

    def __init__(self, database_url: str) -> None:
        self.engine: Engine = create_engine(database_url, pool_size=2, pool_pre_ping=True)

    def create(self, scenario: str, target: str, params: dict[str, Any], duration_s: int) -> int:
        """A new row, before the fault is injected: if the controller dies now, the next
        start finds it and heals."""
        with self.engine.begin() as connection:
            fault_id = connection.scalar(
                insert(faults)
                .values(
                    scenario=scenario,
                    target=target,
                    params=params,
                    duration_s=duration_s,
                    status="starting",
                )
                .returning(faults.c.id)
            )
        return int(cast(int, fault_id))

    def running(self, fault_id: int, started_at: datetime, planned_end: datetime) -> None:
        self._update(fault_id, status="running", started_at=started_at, planned_end=planned_end)

    def finish(
        self, fault_id: int, status: Status, ended_at: datetime, error: str | None = None
    ) -> None:
        self._update(fault_id, status=status, ended_at=ended_at, error=error)

    def abort_unfinished(self, now: datetime) -> list[int]:
        """Marks the faults left starting or running by a controller that died; returns
        their IDs. Their `ended_at` is when they were found and healed."""
        with self.engine.begin() as connection:
            rows = connection.execute(
                update(faults)
                .where(faults.c.status.in_(("starting", "running")))
                .values(status="aborted", ended_at=now)
                .returning(faults.c.id)
            ).all()
        return sorted(row.id for row in rows)

    def get(self, fault_id: int) -> Fault | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(faults).where(faults.c.id == fault_id)).first()
        return None if row is None else Fault(**row._mapping)

    def recent(self, limit: int) -> list[Fault]:
        """The newest faults first."""
        with self.engine.connect() as connection:
            rows = connection.execute(select(faults).order_by(faults.c.id.desc()).limit(limit))
            return [Fault(**row._mapping) for row in rows]

    def close(self) -> None:
        self.engine.dispose()

    def _update(self, fault_id: int, **values: Any) -> None:
        with self.engine.begin() as connection:
            connection.execute(update(faults).where(faults.c.id == fault_id).values(**values))
