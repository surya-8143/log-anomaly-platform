"""Campaigns: many faults in a row, drawn at random from a seed, with quiet gaps between
them (ADR 0031). Their stretch of time is what the detector is evaluated over: alerts in a
fault's window are hits, alerts in the gaps are false alarms.

A campaign:

1. Draws its plan from the seed (`make_plan`): which faults, in which order, and how long
   each gap is. The same seed gives the same plan.
2. Claims the runner: until it ends, no other fault or campaign may start.
3. For each step: waits for the gap, starts the fault, and waits until it has ended.
4. Waits for one more gap, so the last fault's effects can die down inside the campaign.

It stops at the first fault that fails (injecting, a repeated crash or healing): the shop
is then in a state no one planned, and its symptoms would count as false alarms.
"""

import asyncio
import contextlib
import random
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from prometheus_client import Counter, Gauge

from chaos_controller.faults import NotRunningError, Runner, pause_until
from chaos_controller.store import Campaign, CampaignStatus, Fault, Store
from chaos_controller.targets import TargetError
from py_common.logs import get_logger

logger = get_logger()

CAMPAIGNS = Counter("chaos_campaigns_total", "Campaigns by how they ended", ["status"])
CAMPAIGN_ACTIVE = Gauge("chaos_campaign_active", "1 while a campaign runs")

SEED_LIMIT = 2**53  # seeds stay below it: JSON numbers are exact up to there


@dataclass(frozen=True)
class Step:
    """One fault of a campaign, and the quiet time before it."""

    gap_before_s: float
    scenario: str
    duration_s: float


@dataclass(frozen=True)
class Plan:
    steps: tuple[Step, ...]
    final_gap_s: float  # after the last fault

    @property
    def total_s(self) -> float:
        """How long the campaign lasts, healing and injecting aside."""
        return sum(step.gap_before_s + step.duration_s for step in self.steps) + self.final_gap_s

    def as_json(self) -> dict[str, Any]:
        return {"steps": [asdict(step) for step in self.steps], "final_gap_s": self.final_gap_s}


def make_plan(
    durations: Mapping[str, float], count: int, gap_min_s: float, gap_max_s: float, seed: int
) -> Plan:
    """The campaign's faults and gaps, drawn from `seed`. `durations` gives the scenarios to
    draw from, with each one's length; their order does not matter.

    Faults come in shuffled rounds, each scenario once per round, so each comes up as often
    as the others; a round never starts with the scenario that ended the one before. Gaps
    are drawn evenly between `gap_min_s` and `gap_max_s`, to a tenth of a second."""
    if count < 1 or not durations or not 0 <= gap_min_s <= gap_max_s:
        raise ValueError("a plan needs scenarios, a count of 1 or more, and gaps in order")
    rng = random.Random(seed)  # noqa: S311 (repeatable on purpose; nothing secret)
    names = sorted(durations)
    order: list[str] = []
    while len(order) < count:
        round_ = names.copy()
        rng.shuffle(round_)
        if order and len(round_) > 1 and round_[0] == order[-1]:
            round_.append(round_.pop(0))
        order.extend(round_)

    def gap() -> float:
        return min(max(round(rng.uniform(gap_min_s, gap_max_s), 1), gap_min_s), gap_max_s)

    steps = tuple(Step(gap(), name, durations[name]) for name in order[:count])
    return Plan(steps, gap())


@dataclass
class _Running:
    campaign_id: int
    plan: Plan
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None


class Campaigns:
    """Runs one campaign at a time through the runner. `now` is the runner's clock: it
    stamps the campaign's row and times its gaps."""

    def __init__(
        self,
        runner: Runner,
        store: Store,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._runner = runner
        self._store = store
        self._now = now
        self._running: _Running | None = None

    async def start(
        self,
        count: int,
        gap_min_s: float,
        gap_max_s: float,
        scenarios: Iterable[str] | None = None,
        duration_s: float | None = None,
        seed: int | None = None,
    ) -> Campaign:
        """Plans the campaign and starts it; returns its row. `scenarios` defaults to all of
        them; `duration_s`, to each scenario's own length; `seed`, to a random one (it is
        recorded either way). Raises KeyError for an unknown scenario, BusyError if a fault
        or a campaign runs."""
        names = sorted(set(self._runner.scenarios if scenarios is None else scenarios))
        durations = {
            name: self._runner.scenarios[name].duration_s if duration_s is None else duration_s
            for name in names
        }
        if seed is None:
            seed = random.SystemRandom().randrange(SEED_LIMIT)
        plan = make_plan(durations, count, gap_min_s, gap_max_s, seed)

        def create() -> int:
            started = self._now()
            return self._store.create_campaign(
                {
                    "seed": seed,
                    "scenarios": names,
                    "gap_min_s": gap_min_s,
                    "gap_max_s": gap_max_s,
                    "duration_s": duration_s,
                    "plan": plan.as_json(),
                    "started_at": started,
                    "planned_end": started + timedelta(seconds=plan.total_s),
                }
            )

        campaign_id = await self._runner.claim(create)
        running = _Running(campaign_id, plan)
        self._running = running
        running.task = asyncio.create_task(self._run(running))
        CAMPAIGN_ACTIVE.set(1)
        campaign = await self._get(campaign_id)
        logger.info(
            "campaign started",
            campaign_id=campaign_id,
            faults=len(plan.steps),
            seed=seed,
            planned_end=campaign.as_json()["planned_end"],
        )
        return campaign

    async def stop(self, campaign_id: int) -> Campaign:
        """Ends the running campaign now, healing its fault if one is in place; returns its
        row."""
        running = self._running
        if running is None or running.campaign_id != campaign_id or running.task is None:
            raise NotRunningError(f"campaign {campaign_id} is not running")
        running.stop.set()
        await running.task
        return await self._get(campaign_id)

    async def wait(self) -> None:
        """Until the running campaign, if any, has ended (tests use it)."""
        if self._running is not None and self._running.task is not None:
            await self._running.task

    def current(self) -> int | None:
        return None if self._running is None else self._running.campaign_id

    async def abort_leftovers(self) -> list[int]:
        """At start: marks the campaigns a controller that died left running as `aborted`
        (their faults are the runner's to heal). Returns their IDs."""
        aborted = await asyncio.to_thread(self._store.abort_unfinished_campaigns, self._now())
        if aborted:
            logger.warning("unfinished campaigns aborted", campaign_ids=aborted)
        return aborted

    async def close(self) -> None:
        """At shutdown: the running campaign is stopped, and its fault healed."""
        if self._running is not None:
            await self.stop(self._running.campaign_id)

    async def get(self, campaign_id: int) -> Campaign | None:
        return await asyncio.to_thread(self._store.get_campaign, campaign_id)

    async def recent(self, limit: int) -> list[Campaign]:
        return await asyncio.to_thread(self._store.recent_campaigns, limit)

    async def faults_of(self, campaign_id: int) -> list[Fault]:
        return await asyncio.to_thread(self._store.faults_of, campaign_id)

    async def _run(self, running: _Running) -> None:
        status: CampaignStatus = "ended"
        error = None
        try:
            for step in running.plan.steps:
                if await self._gap(step.gap_before_s, running.stop):
                    status = "stopped"
                    break
                try:
                    fault = await self._runner.start(
                        step.scenario, step.duration_s, campaign_id=running.campaign_id
                    )
                except TargetError as exc:  # the runner healed it and recorded it as failed
                    status, error = "failed", f"{step.scenario} could not be injected: {exc}"
                    break
                fault = await self._sit_out(fault, running.stop)
                if fault.status == "failed":
                    status, error = "failed", f"fault {fault.id} ({fault.scenario}): {fault.error}"
                    break
                if running.stop.is_set():
                    status = "stopped"
                    break
            else:
                if await self._gap(running.plan.final_gap_s, running.stop):
                    status = "stopped"
        except Exception as exc:  # a bug: recorded, rather than a campaign that never ends
            status, error = "failed", f"{type(exc).__name__}: {exc}"
        self._runner.release(running.campaign_id)
        await asyncio.to_thread(
            self._store.finish_campaign, running.campaign_id, status, self._now(), error
        )
        self._running = None
        CAMPAIGN_ACTIVE.set(0)
        CAMPAIGNS.labels(status=status).inc()
        if status in ("ended", "stopped"):
            logger.info("campaign ended", campaign_id=running.campaign_id, status=status)
        else:
            logger.error(
                "campaign failed", campaign_id=running.campaign_id, status=status, err=error
            )

    async def _gap(self, seconds: float, stop: asyncio.Event) -> bool:
        """Quiet time, timed by the ground truth's clock. True if the campaign was stopped."""
        return await pause_until(self._now, self._now() + timedelta(seconds=seconds), stop)

    async def _sit_out(self, fault: Fault, stop: asyncio.Event) -> Fault:
        """Waits until the fault has ended, stopping it if the campaign is stopped first.
        Returns its final row."""
        ended = asyncio.create_task(self._runner.wait())
        stopping = asyncio.create_task(stop.wait())
        await asyncio.wait((ended, stopping), return_when=asyncio.FIRST_COMPLETED)
        stopping.cancel()
        if not ended.done():
            with contextlib.suppress(NotRunningError):  # it ended meanwhile
                await self._runner.stop(fault.id)
            await ended
        final = await self._runner.get(fault.id)
        if final is None:  # the runner wrote it, so only a bug gets here
            raise RuntimeError(f"fault {fault.id} is not in the database")
        return final

    async def _get(self, campaign_id: int) -> Campaign:
        campaign = await self.get(campaign_id)
        if campaign is None:  # written by start, so only a bug gets here
            raise RuntimeError(f"campaign {campaign_id} is not in the database")
        return campaign
