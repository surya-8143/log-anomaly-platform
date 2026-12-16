"""The ground truth, in platform-db: one row per fault, with when it really started and
ended. The detector's evaluation (task 5.6) compares its incidents with these windows.
A campaign's row says which stretch of time it covered: inside it, an alert outside every
fault's window is a false alarm.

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
    Float,
    ForeignKey,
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

# How a campaign's row ends: as a fault's, but it has no `starting`. `failed` means one of
# its faults failed (`error` says which), and the campaign went no further.
CampaignStatus = Literal["running", "ended", "stopped", "failed", "aborted"]
CAMPAIGN_STATUSES = ("running", "ended", "stopped", "failed", "aborted")

metadata = MetaData(
    schema=SCHEMA,
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    },
)

campaigns = Table(
    "campaigns",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    # What was asked for: the plan follows from these (campaigns.make_plan).
    Column("seed", BigInteger, nullable=False),
    Column("scenarios", JSONB, nullable=False),  # the names drawn from
    Column("gap_min_s", Float, nullable=False),
    Column("gap_max_s", Float, nullable=False),
    Column("duration_s", Float),  # every fault's length; null: each scenario's own
    Column("plan", JSONB, nullable=False),  # {"steps": [...], "final_gap_s": ...}
    # The stretch of time the campaign covers, from its first gap to the end of its last.
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("planned_end", DateTime(timezone=True), nullable=False),
    Column("ended_at", DateTime(timezone=True)),
    Column("status", String(16), nullable=False),
    Column("error", Text),
    CheckConstraint(f"status IN {CAMPAIGN_STATUSES}", name="status"),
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
    # The campaign that started it; null for a fault started on its own.
    Column("campaign_id", BigInteger, ForeignKey(campaigns.c.id), index=True),
    CheckConstraint(f"status IN {STATUSES}", name="status"),
)


def iso(value: datetime | None) -> str | None:
    """A time as JSON gives it: ISO 8601 with milliseconds and the UTC offset."""
    return None if value is None else value.isoformat(timespec="milliseconds")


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
    campaign_id: int | None

    def as_json(self) -> dict[str, Any]:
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
            "campaign_id": self.campaign_id,
        }


@dataclass(frozen=True)
class Campaign:
    """One row of chaos.campaigns."""

    id: int
    seed: int
    scenarios: list[str]
    gap_min_s: float
    gap_max_s: float
    duration_s: float | None
    plan: dict[str, Any]
    started_at: datetime
    planned_end: datetime
    ended_at: datetime | None
    status: CampaignStatus
    error: str | None

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "seed": self.seed,
            "scenarios": self.scenarios,
            "gap_min_s": self.gap_min_s,
            "gap_max_s": self.gap_max_s,
            "duration_s": self.duration_s,
            "plan": self.plan,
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

    def create(
        self,
        scenario: str,
        target: str,
        params: dict[str, Any],
        duration_s: int,
        campaign_id: int | None = None,
    ) -> int:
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
                    campaign_id=campaign_id,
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

    def faults_of(self, campaign_id: int) -> list[Fault]:
        """A campaign's faults, in the order they ran."""
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(faults).where(faults.c.campaign_id == campaign_id).order_by(faults.c.id)
            )
            return [Fault(**row._mapping) for row in rows]

    def get(self, fault_id: int) -> Fault | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(faults).where(faults.c.id == fault_id)).first()
        return None if row is None else Fault(**row._mapping)

    def recent(self, limit: int) -> list[Fault]:
        """The newest faults first."""
        with self.engine.connect() as connection:
            rows = connection.execute(select(faults).order_by(faults.c.id.desc()).limit(limit))
            return [Fault(**row._mapping) for row in rows]

    # ---------------------------------------------------------------- campaigns

    def create_campaign(self, campaign: dict[str, Any]) -> int:
        """A new campaign, already running: its first gap starts at `started_at`."""
        with self.engine.begin() as connection:
            campaign_id = connection.scalar(
                insert(campaigns).values(**campaign, status="running").returning(campaigns.c.id)
            )
        return int(cast(int, campaign_id))

    def finish_campaign(
        self,
        campaign_id: int,
        status: CampaignStatus,
        ended_at: datetime,
        error: str | None = None,
    ) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                update(campaigns)
                .where(campaigns.c.id == campaign_id)
                .values(status=status, ended_at=ended_at, error=error)
            )

    def abort_unfinished_campaigns(self, now: datetime) -> list[int]:
        """Marks the campaigns a controller that died left running; returns their IDs.
        They are not resumed: a campaign with a hole in it would measure the hole."""
        with self.engine.begin() as connection:
            rows = connection.execute(
                update(campaigns)
                .where(campaigns.c.status == "running")
                .values(status="aborted", ended_at=now)
                .returning(campaigns.c.id)
            ).all()
        return sorted(row.id for row in rows)

    def get_campaign(self, campaign_id: int) -> Campaign | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(campaigns).where(campaigns.c.id == campaign_id)).first()
        return None if row is None else Campaign(**row._mapping)

    def recent_campaigns(self, limit: int) -> list[Campaign]:
        """The newest campaigns first."""
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(campaigns).order_by(campaigns.c.id.desc()).limit(limit)
            )
            return [Campaign(**row._mapping) for row in rows]

    def close(self) -> None:
        self.engine.dispose()

    def _update(self, fault_id: int, **values: Any) -> None:
        with self.engine.begin() as connection:
            connection.execute(update(faults).where(faults.c.id == fault_id).values(**values))
