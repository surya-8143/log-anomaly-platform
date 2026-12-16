"""The runner: one fault at a time, healed on time or on request, and its ground truth in
Postgres. The targets' network is a recorder; durations are fractions of a second."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from prometheus_client import REGISTRY

from chaos_controller.faults import BusyError, NotRunningError, Runner
from chaos_controller.scenarios import SCENARIOS, CrashLoop, Scenario, Targets
from chaos_controller.store import Store
from chaos_controller.targets import TargetError
from chaos_testing import Database, Recorder, SteppedClock

FAST_CRASHES = CrashLoop("fast_crash", "shop-payments", "crashes every 0.1 s", 1, every_s=0.1)


@dataclass(frozen=True)
class SlowToInject(Scenario):
    """Takes 0.2 s to be in place, and says when it begins; healing is instant."""

    injecting: asyncio.Event = field(default_factory=asyncio.Event, kw_only=True)

    async def inject(self, targets: Targets, duration_s: int) -> None:
        self.injecting.set()
        await asyncio.sleep(0.2)

    async def heal(self, targets: Targets) -> None:
        pass


def with_runner[T](
    database: Database,
    recorder: Recorder,
    work: Callable[[Runner], Awaitable[T]],
    scenarios: dict[str, Scenario] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> T:
    async def go() -> T:
        store = Store(database.url)
        try:
            return await work(Runner(scenarios or SCENARIOS, recorder.targets(), store, now))
        finally:
            store.close()

    return asyncio.run(go())


def metric(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_a_fault_lasts_its_time_then_is_healed(database: Database, recorder: Recorder) -> None:
    async def work(runner: Runner) -> Any:
        started = await runner.start("db_outage", 0.3)
        assert started.status == "running"
        assert runner.current() == started.id
        await runner.wait()
        return started

    started = with_runner(database, recorder, work)

    [row] = database.rows("SELECT * FROM chaos.faults")
    assert row["id"] == started.id
    assert (row["scenario"], row["target"], row["status"]) == ("db_outage", "orders-db", "ended")
    assert row["started_at"] < row["ended_at"]
    assert row["ended_at"] - row["started_at"] >= timedelta(seconds=0.3)
    assert row["planned_end"] - row["started_at"] == timedelta(seconds=0.3)
    assert row["error"] is None
    assert [target for target, _, _ in recorder.made()] == ["toxiproxy"] * 3  # in, heal x2


def test_a_fault_ends_by_the_ground_truth_clock_not_the_event_loops(
    database: Database, recorder: Recorder
) -> None:
    clock = SteppedClock()

    async def work(runner: Runner) -> float:
        await runner.start("db_outage", 3)
        loop = asyncio.get_running_loop()
        began = loop.time()
        clock.ahead = timedelta(seconds=2.5)  # the loop's clock had fallen behind
        await runner.wait()
        return loop.time() - began

    took = with_runner(database, recorder, work, now=clock)

    [row] = database.rows("SELECT * FROM chaos.faults")
    assert took < 2  # 3 s by the loop's clock; the ground truth's ran out 0.5 s later
    assert timedelta(0) <= row["ended_at"] - row["planned_end"] < timedelta(seconds=1)


def test_a_fault_can_be_stopped_early(database: Database, recorder: Recorder) -> None:
    async def work(runner: Runner) -> Any:
        fault = await runner.start("error_spike", 60)
        recorder.made()
        return await runner.stop(fault.id)

    stopped = with_runner(database, recorder, work)

    assert stopped.status == "stopped"
    assert stopped.ended_at is not None
    assert stopped.started_at is not None
    assert stopped.ended_at - stopped.started_at < timedelta(seconds=5)
    assert recorder.made() == [("shop-orders", "DELETE", "/admin/faults")]


def test_one_fault_at_a_time(database: Database, recorder: Recorder) -> None:
    async def work(runner: Runner) -> None:
        first = await runner.start("slow_payments", 60)
        with pytest.raises(BusyError, match=rf"fault {first.id} \(slow_payments\) runs until"):
            await runner.start("db_outage", 60)
        await runner.stop(first.id)
        second = await runner.start("db_outage", 0.05)  # free again
        await runner.wait()
        assert second.id == first.id + 1

    with_runner(database, recorder, work)

    assert [
        row["status"] for row in database.rows("SELECT status FROM chaos.faults ORDER BY id")
    ] == [
        "stopped",
        "ended",
    ]


def test_only_the_running_fault_can_be_stopped(database: Database, recorder: Recorder) -> None:
    async def work(runner: Runner) -> None:
        fault = await runner.start("db_outage", 0.05)
        await runner.wait()
        with pytest.raises(NotRunningError):
            await runner.stop(fault.id)

    with_runner(database, recorder, work)


def test_a_fault_stopped_while_it_is_injected_is_healed_once_in_place(
    database: Database, recorder: Recorder
) -> None:
    slow = SlowToInject("slow", "orders-db", "slow to inject", 60)

    async def work(runner: Runner) -> Any:
        starting = asyncio.create_task(runner.start("slow", 60))
        await slow.injecting.wait()
        fault_id = runner.current()
        assert fault_id is not None
        stopped = await runner.stop(fault_id)
        await starting
        return stopped

    stopped = with_runner(database, recorder, work, {"slow": slow})

    assert stopped.status == "stopped"
    assert stopped.started_at is not None  # it was in place, if only for a moment


def test_a_fault_that_cannot_be_injected_is_healed_and_recorded_as_failed(
    database: Database, recorder: Recorder
) -> None:
    recorder.failing.add("toxiproxy")

    async def work(runner: Runner) -> None:
        with pytest.raises(TargetError, match="500"):
            await runner.start("db_outage", 60)
        assert runner.current() is None  # free for the next one

    with_runner(database, recorder, work)

    [row] = database.rows("SELECT * FROM chaos.faults")
    assert row["status"] == "failed"
    assert row["started_at"] is None  # it never was in place: no ground-truth window
    assert "toxiproxy" in row["error"]
    assert ("toxiproxy", "POST", "/proxies/orders-db") in recorder.made()[1:]  # healed


def test_a_crash_loop_crashes_again_while_it_lasts(database: Database, recorder: Recorder) -> None:
    async def work(runner: Runner) -> None:
        await runner.start("fast_crash", 0.55)
        await runner.wait()

    with_runner(database, recorder, work, {"fast_crash": FAST_CRASHES})

    made = recorder.made()
    crashes = made.count(("docker", "crash", "shop-payments"))
    # At once, then every 0.1 s for 0.55 s: 6 at most; fewer on a busy machine.
    assert 3 <= crashes <= 6
    assert made[-1] == ("docker", "ensure_running", "shop-payments")


def test_a_crash_that_fails_midway_ends_the_fault_as_failed(
    database: Database, recorder: Recorder
) -> None:
    async def work(runner: Runner) -> None:
        await runner.start("fast_crash", 5)
        recorder.failing.add("docker")  # the next crash fails, and so does healing
        await runner.wait()

    with_runner(database, recorder, work, {"fast_crash": FAST_CRASHES})

    [row] = database.rows("SELECT status, error FROM chaos.faults")
    assert row["status"] == "failed"
    assert row["error"].startswith("healing: shop-payments")


def test_faults_left_by_a_controller_that_died_are_healed_at_start(
    database: Database, recorder: Recorder
) -> None:
    database.execute(
        "INSERT INTO chaos.faults (scenario, target, params, duration_s, status)"
        " VALUES ('db_outage', 'orders-db', '{}', 60, 'running'),"
        " ('error_spike', 'shop-orders', '{}', 60, 'starting'),"
        " ('db_latency', 'orders-db', '{}', 60, 'ended')"
    )

    aborted = with_runner(database, recorder, lambda runner: runner.heal_leftovers())

    assert aborted == [1, 2]
    rows = database.rows("SELECT status, ended_at FROM chaos.faults ORDER BY id")
    assert [row["status"] for row in rows] == ["aborted", "aborted", "ended"]
    assert rows[0]["ended_at"] is not None
    # Every scenario's target was healed, whatever was left.
    made = set(recorder.made())
    assert {
        ("toxiproxy", "POST", "/proxies/orders-db"),
        ("shop-orders", "DELETE", "/admin/faults"),
        ("shop-storefront", "DELETE", "/admin/faults"),
        ("shop-payments", "DELETE", "/admin/faults"),
        ("docker", "ensure_running", "shop-payments"),
    } <= made


def test_healing_at_start_goes_on_when_a_target_is_down(
    database: Database, recorder: Recorder
) -> None:
    recorder.failing.add("toxiproxy")

    with_runner(database, recorder, lambda runner: runner.heal_leftovers())

    assert ("shop-orders", "DELETE", "/admin/faults") in recorder.made()


def test_faults_are_counted_and_the_active_one_shown(
    database: Database, recorder: Recorder
) -> None:
    ended = metric("chaos_faults_total", scenario="db_latency", status="ended")

    async def work(runner: Runner) -> float:
        await runner.start("db_latency", 0.1)
        active = metric("chaos_fault_active", scenario="db_latency")
        await runner.wait()
        return active

    assert with_runner(database, recorder, work) == 1.0
    assert metric("chaos_fault_active", scenario="db_latency") == 0.0
    assert metric("chaos_faults_total", scenario="db_latency", status="ended") == ended + 1
