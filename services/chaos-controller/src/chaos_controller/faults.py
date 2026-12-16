"""The runner: one fault at a time, from injection to healing, with its ground truth.

1. A row is written first (status `starting`), so a controller that dies mid-way leaves a
   trace; the next start heals and marks it `aborted`.
2. The scenario injects the fault. If that fails, it is healed anyway (part of it may have
   taken), and the row says `failed`.
3. The row records `started_at`: from here on, the detector should notice.
4. The fault lasts its duration, or until stopped. A crash loop repeats meanwhile. Both
   are timed by the clock that stamps the rows (see TICK_S).
5. The scenario heals, and the row records `ended_at`.

A campaign (campaigns.py) claims the runner for its whole length: meanwhile it starts only
that campaign's faults.
"""

import asyncio
import contextlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from prometheus_client import Counter, Gauge

from chaos_controller.scenarios import Scenario, Targets
from chaos_controller.store import Fault, Status, Store
from chaos_controller.targets import TargetError
from py_common.logs import get_logger

logger = get_logger()

FAULTS = Counter(
    "chaos_faults_total", "Faults by scenario and how they ended", ["scenario", "status"]
)
ACTIVE = Gauge("chaos_fault_active", "1 while a fault of this scenario is in place", ["scenario"])

TICK_S = 0.5
"""How often a running fault looks at the clock. A fault ends by the clock that stamps its
row, the shop's log lines and the hooks' expiry, not by the event loop's: in Docker
Desktop's VM the loop's clock runs about 6 % slow (the wall clock is put right every 30 s
or so), so a 120 s fault timed by the loop ended 7 s after the shop's hook had expired."""


class BusyError(RuntimeError):
    """A fault or a campaign is already running: one at a time keeps each ground-truth
    window clean."""


class NotRunningError(RuntimeError):
    """Stop was asked for a fault or a campaign that is not the running one."""


async def pause_until(now: Callable[[], datetime], until: datetime, stop: asyncio.Event) -> bool:
    """Waits until `until` by the clock `now`, looking at it every TICK_S. Returns True if
    `stop` was set (at once, when it is)."""
    while (left := (until - now()).total_seconds()) > 0:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), min(left, TICK_S))
        if stop.is_set():
            return True
    return stop.is_set()


@dataclass
class _Running:
    fault_id: int
    scenario: Scenario
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None


class Runner:
    """Runs faults on an asyncio loop. `now` is the clock for the ground truth, and for how
    long a fault lasts."""

    def __init__(
        self,
        scenarios: Mapping[str, Scenario],
        targets: Targets,
        store: Store,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.scenarios = scenarios
        self._targets = targets
        self._store = store
        self._now = now
        self._running: _Running | None = None
        self._campaign: int | None = None  # the campaign that has claimed the runner
        self._lock = asyncio.Lock()  # one start, stop or claim at a time

    async def start(
        self, name: str, duration_s: float | None = None, *, campaign_id: int | None = None
    ) -> Fault:
        """Injects the scenario's fault, then returns its row. Raises KeyError for an
        unknown scenario, BusyError if a fault runs or another campaign has claimed the
        runner, TargetError if injecting failed."""
        scenario = self.scenarios[name]
        seconds = scenario.duration_s if duration_s is None else duration_s
        async with self._lock:
            await self._refuse_if_busy(campaign_id)
            fault_id = await asyncio.to_thread(
                self._store.create,
                scenario.name,
                scenario.target,
                scenario.params,
                int(seconds),
                campaign_id,
            )
            running = _Running(fault_id, scenario)
            self._running = running
            try:
                await scenario.inject(self._targets, max(int(seconds), 1))
            except Exception as exc:  # a bug too: heal and record it, then raise it
                await self._heal(scenario)
                await self._finish(running, "failed", str(exc))
                raise
            started = self._now()
            await asyncio.to_thread(
                self._store.running, fault_id, started, started + timedelta(seconds=seconds)
            )
            ACTIVE.labels(scenario=scenario.name).set(1)
            logger.info(
                "fault started",
                fault_id=fault_id,
                scenario=scenario.name,
                target=scenario.target,
                duration_s=seconds,
            )
            running.task = asyncio.create_task(self._last(running, started, seconds))
        return await self._get(fault_id)

    async def claim(self, create: Callable[[], int]) -> int:
        """For a campaign: once no fault runs and no other campaign has the runner, calls
        `create` (in a thread), which writes the campaign's row and returns its ID. Until
        `release`, the runner starts only faults of that campaign."""
        async with self._lock:
            await self._refuse_if_busy(None)
            campaign_id = await asyncio.to_thread(create)
            self._campaign = campaign_id
            return campaign_id

    def release(self, campaign_id: int) -> None:
        if self._campaign == campaign_id:
            self._campaign = None

    async def stop(self, fault_id: int) -> Fault:
        """Heals the running fault now; returns its row. A fault still being injected is
        stopped once it is in place."""
        async with self._lock:  # start holds it until the fault is in place
            running = self._running
            if running is None or running.fault_id != fault_id or running.task is None:
                raise NotRunningError(f"fault {fault_id} is not running")
            running.stop.set()
        await running.task
        return await self._get(fault_id)

    async def wait(self) -> None:
        """Until the running fault, if any, has ended (tests use it)."""
        if self._running is not None and self._running.task is not None:
            await self._running.task

    def current(self) -> int | None:
        return None if self._running is None else self._running.fault_id

    async def heal_leftovers(self) -> list[int]:
        """At start: heals everything a controller that died may have left in place, and
        marks its unfinished faults `aborted`. Returns their IDs."""
        aborted = await asyncio.to_thread(self._store.abort_unfinished, self._now())
        for scenario in self.scenarios.values():
            await self._heal(scenario)
        if aborted:
            logger.warning("unfinished faults healed", fault_ids=aborted)
        return aborted

    async def close(self) -> None:
        """At shutdown: the running fault is healed and recorded as stopped."""
        if self._running is not None:
            await self.stop(self._running.fault_id)

    async def _last(self, running: _Running, started: datetime, seconds: float) -> None:
        """The fault's life: wait until its planned end, repeating on schedule if the
        scenario does, then heal."""
        scenario = running.scenario
        end = started + timedelta(seconds=seconds)
        every = timedelta(seconds=scenario.every_s) if scenario.every_s else None
        next_repeat = None if every is None else started + every
        status: Status = "ended"
        error = None
        try:
            while self._now() < end:
                wake = end if next_repeat is None else min(end, next_repeat)
                if await pause_until(self._now, wake, running.stop):
                    status = "stopped"
                    break
                if (
                    every is not None
                    and next_repeat is not None
                    and next_repeat <= self._now() < end
                ):
                    await scenario.repeat(self._targets)
                    while next_repeat <= self._now():  # a slow repeat skips, never bunches
                        next_repeat += every
        except Exception as exc:
            status, error = "failed", str(exc)
        try:
            await self._heal(scenario, raise_errors=True)
        except TargetError as exc:
            status, error = "failed", f"healing: {exc}"
        await self._finish(running, status, error)

    async def _heal(self, scenario: Scenario, raise_errors: bool = False) -> None:
        try:
            await scenario.heal(self._targets)
        except TargetError as exc:
            if raise_errors:
                raise
            logger.warning("healing failed", scenario=scenario.name, err=exc)

    async def _finish(self, running: _Running, status: Status, error: str | None) -> None:
        await asyncio.to_thread(self._store.finish, running.fault_id, status, self._now(), error)
        self._running = None
        name = running.scenario.name
        ACTIVE.labels(scenario=name).set(0)
        FAULTS.labels(scenario=name, status=status).inc()
        if status in ("ended", "stopped"):
            logger.info("fault ended", fault_id=running.fault_id, scenario=name, status=status)
        else:
            logger.error(
                "fault failed", fault_id=running.fault_id, scenario=name, status=status, err=error
            )

    async def get(self, fault_id: int) -> Fault | None:
        return await asyncio.to_thread(self._store.get, fault_id)

    async def recent(self, limit: int) -> list[Fault]:
        return await asyncio.to_thread(self._store.recent, limit)

    async def _refuse_if_busy(self, campaign_id: int | None) -> None:
        if self._campaign is not None and campaign_id != self._campaign:
            raise BusyError(
                f"campaign {self._campaign} is running; nothing else starts until it ends"
            )
        if self._running is not None:
            fault = await self._get(self._running.fault_id)
            raise BusyError(
                f"fault {fault.id} ({fault.scenario}) runs until {fault.planned_end:%H:%M:%S} UTC"
                if fault.planned_end
                else f"fault {fault.id} ({fault.scenario}) is starting"
            )

    async def _get(self, fault_id: int) -> Fault:
        fault = await self.get(fault_id)
        if fault is None:  # the runner wrote it, so only a bug gets here
            raise RuntimeError(f"fault {fault_id} is not in the database")
        return fault
