"""Campaigns: the plan drawn from a seed (its properties), then campaigns run through the
runner, with recorded targets and a real Postgres. Durations and gaps are fractions of a
second."""

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from prometheus_client import REGISTRY

from chaos_controller.campaigns import SEED_LIMIT, Campaigns, make_plan
from chaos_controller.faults import BusyError, NotRunningError, Runner
from chaos_controller.scenarios import SCENARIOS
from chaos_controller.store import Store
from chaos_testing import Database, Recorder, SteppedClock

DURATIONS = {name: float(scenario.duration_s) for name, scenario in SCENARIOS.items()}
some_scenarios = st.sets(st.sampled_from(sorted(SCENARIOS)), min_size=1)
seeds = st.integers(0, SEED_LIMIT - 1)


# ---------------------------------------------------------------- the plan


@given(
    names=some_scenarios,
    count=st.integers(1, 40),
    gaps=st.tuples(st.integers(1, 3_600), st.integers(1, 3_600)).map(sorted),
    seed=seeds,
)
def test_a_plan_gives_every_scenario_its_turn_with_gaps_in_bounds(
    names: set[str], count: int, gaps: list[int], seed: int
) -> None:
    durations = {name: DURATIONS[name] for name in names}
    gap_min, gap_max = gaps

    plan = make_plan(durations, count, gap_min, gap_max, seed)

    order = [step.scenario for step in plan.steps]
    assert len(order) == count
    for start in range(0, count, len(names)):  # rounds: each scenario once
        round_ = order[start : start + len(names)]
        assert len(set(round_)) == len(round_)
    if len(names) > 1:
        assert all(one != other for one, other in itertools.pairwise(order))
    all_gaps = [step.gap_before_s for step in plan.steps] + [plan.final_gap_s]
    assert all(gap_min <= gap <= gap_max for gap in all_gaps)
    assert all(step.duration_s == durations[step.scenario] for step in plan.steps)
    assert plan.total_s == pytest.approx(sum(all_gaps) + sum(durations[name] for name in order))


@given(names=some_scenarios, count=st.integers(1, 40), seed=seeds)
def test_the_same_seed_gives_the_same_plan(names: set[str], count: int, seed: int) -> None:
    forward = {name: DURATIONS[name] for name in sorted(names)}
    backward = {name: DURATIONS[name] for name in sorted(names, reverse=True)}

    assert make_plan(forward, count, 10, 600, seed) == make_plan(backward, count, 10, 600, seed)


def test_other_seeds_give_other_plans() -> None:
    assert len({make_plan(DURATIONS, 12, 10, 600, seed) for seed in range(20)}) == 20


@pytest.mark.parametrize(
    ("durations", "count", "gap_min", "gap_max"),
    [(DURATIONS, 0, 1, 2), (DURATIONS, 1, 3, 2), (DURATIONS, 1, -1, 2), ({}, 1, 1, 2)],
)
def test_an_impossible_plan_is_refused(
    durations: dict[str, float], count: int, gap_min: int, gap_max: int
) -> None:
    with pytest.raises(ValueError, match="a plan needs"):
        make_plan(durations, count, gap_min, gap_max, seed=1)


# ---------------------------------------------------------------- running campaigns


def with_campaigns[T](
    database: Database,
    recorder: Recorder,
    work: Callable[[Campaigns, Runner], Awaitable[T]],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> T:
    async def go() -> T:
        store = Store(database.url)
        try:
            runner = Runner(SCENARIOS, recorder.targets(), store, now)
            return await work(Campaigns(runner, store, now), runner)
        finally:
            store.close()

    return asyncio.run(go())


async def until(condition: Callable[[], bool], timeout_s: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while not condition():
        assert loop.time() < deadline, f"not within {timeout_s:.0f} s"
        await asyncio.sleep(0.01)


def metric(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def fault_status(database: Database, fault_id: int) -> str | None:
    status: str | None = database.scalar(
        "SELECT status FROM chaos.faults WHERE id = :id", id=fault_id
    )
    return status


def test_a_campaign_runs_its_plan_with_quiet_time_around_each_fault(
    database: Database, recorder: Recorder
) -> None:
    ended_before = metric("chaos_campaigns_total", status="ended")

    async def work(campaigns: Campaigns, _: Runner) -> Any:
        campaign = await campaigns.start(
            3, 0.2, 0.2, scenarios=["error_spike", "db_outage"], duration_s=0.3, seed=7
        )
        assert campaign.status == "running"
        assert campaigns.current() == campaign.id
        assert metric("chaos_campaign_active") == 1
        await campaigns.wait()
        return campaign

    started = with_campaigns(database, recorder, work)

    [campaign] = database.rows("SELECT * FROM chaos.campaigns")
    assert (campaign["status"], campaign["error"]) == ("ended", None)
    assert (campaign["seed"], campaign["scenarios"]) == (7, ["db_outage", "error_spike"])
    faults = database.rows("SELECT * FROM chaos.faults ORDER BY id")
    assert [fault["scenario"] for fault in faults] == [
        step["scenario"] for step in started.plan["steps"]
    ]
    assert {(fault["campaign_id"], fault["status"]) for fault in faults} == {(1, "ended")}
    quiet_from = campaign["started_at"]  # each gap: from the end of the fault before
    for fault in faults:
        assert fault["started_at"] - quiet_from >= timedelta(seconds=0.2)
        quiet_from = fault["ended_at"]
    assert campaign["ended_at"] - quiet_from >= timedelta(seconds=0.2)
    assert metric("chaos_campaigns_total", status="ended") == ended_before + 1
    assert metric("chaos_campaign_active") == 0


def test_while_a_campaign_runs_no_other_fault_or_campaign_starts(
    database: Database, recorder: Recorder
) -> None:
    async def work(campaigns: Campaigns, runner: Runner) -> Any:
        campaign = await campaigns.start(2, 30, 30, duration_s=1, seed=1)  # in its first gap
        with pytest.raises(BusyError, match=rf"campaign {campaign.id} is running"):
            await runner.start("db_outage")
        with pytest.raises(BusyError, match=rf"campaign {campaign.id} is running"):
            await campaigns.start(1, 1, 1)
        return await campaigns.stop(campaign.id)

    stopped = with_campaigns(database, recorder, work)

    assert stopped.status == "stopped"
    assert stopped.ended_at is not None
    assert database.scalar("SELECT count(*) FROM chaos.campaigns") == 1  # no row if refused
    assert database.scalar("SELECT count(*) FROM chaos.faults") == 0
    assert recorder.made() == []


def test_a_campaign_cannot_start_while_a_fault_runs(database: Database, recorder: Recorder) -> None:
    async def work(campaigns: Campaigns, runner: Runner) -> None:
        fault = await runner.start("error_spike", 60)
        with pytest.raises(BusyError, match=rf"fault {fault.id} \(error_spike\) runs until"):
            await campaigns.start(1, 1, 1)
        await runner.stop(fault.id)
        campaign = await campaigns.start(1, 30, 30, duration_s=1)  # free again
        await campaigns.stop(campaign.id)

    with_campaigns(database, recorder, work)

    assert database.scalar("SELECT count(*) FROM chaos.campaigns") == 1


def test_stopping_a_campaign_heals_its_fault_and_starts_no_more(
    database: Database, recorder: Recorder
) -> None:
    async def work(campaigns: Campaigns, runner: Runner) -> Any:
        campaign = await campaigns.start(
            3, 0.05, 0.05, scenarios=["error_spike"], duration_s=60, seed=1
        )
        await until(lambda: fault_status(database, 1) == "running")
        recorder.made()
        stopped = await campaigns.stop(campaign.id)
        assert (campaigns.current(), runner.current()) == (None, None)
        with pytest.raises(NotRunningError):
            await campaigns.stop(campaign.id)
        return stopped

    stopped = with_campaigns(database, recorder, work)

    assert stopped.status == "stopped"
    assert database.rows("SELECT id, status FROM chaos.faults") == [{"id": 1, "status": "stopped"}]
    assert recorder.made() == [("shop-orders", "DELETE", "/admin/faults")]


def test_a_fault_stopped_on_its_own_does_not_end_its_campaign(
    database: Database, recorder: Recorder
) -> None:
    async def work(campaigns: Campaigns, runner: Runner) -> None:
        await campaigns.start(2, 0.05, 0.05, scenarios=["error_spike"], duration_s=0.5, seed=1)
        await until(lambda: fault_status(database, 1) == "running")
        await runner.stop(1)
        await campaigns.wait()

    with_campaigns(database, recorder, work)

    assert database.scalar("SELECT status FROM chaos.campaigns") == "ended"
    faults = database.rows("SELECT status, campaign_id FROM chaos.faults ORDER BY id")
    assert faults == [
        {"status": "stopped", "campaign_id": 1},
        {"status": "ended", "campaign_id": 1},
    ]


def test_a_fault_that_cannot_be_injected_ends_its_campaign(
    database: Database, recorder: Recorder
) -> None:
    recorder.failing.add("toxiproxy")

    async def work(campaigns: Campaigns, _: Runner) -> None:
        await campaigns.start(3, 0.05, 0.05, scenarios=["db_outage"], duration_s=1, seed=1)
        await campaigns.wait()

    with_campaigns(database, recorder, work)

    [campaign] = database.rows("SELECT status, error FROM chaos.campaigns")
    assert campaign["status"] == "failed"
    assert campaign["error"].startswith("db_outage could not be injected: toxiproxy")
    assert database.rows("SELECT status FROM chaos.faults") == [{"status": "failed"}]  # no more


def test_a_fault_that_cannot_be_healed_ends_its_campaign(
    database: Database, recorder: Recorder
) -> None:
    async def work(campaigns: Campaigns, _: Runner) -> None:
        await campaigns.start(3, 0.05, 0.05, scenarios=["error_spike"], duration_s=0.3, seed=1)
        await until(lambda: fault_status(database, 1) == "running")
        recorder.failing.add("shop-orders")
        await campaigns.wait()

    with_campaigns(database, recorder, work)

    [campaign] = database.rows("SELECT status, error FROM chaos.campaigns")
    assert campaign["status"] == "failed"
    assert campaign["error"].startswith("fault 1 (error_spike): healing: shop-orders")
    assert database.rows("SELECT status FROM chaos.faults") == [{"status": "failed"}]


def test_the_gaps_are_timed_by_the_ground_truth_clock(
    database: Database, recorder: Recorder
) -> None:
    clock = SteppedClock()

    async def work(campaigns: Campaigns, _: Runner) -> float:
        campaign = await campaigns.start(1, 3, 3, scenarios=["db_outage"], duration_s=60)
        loop = asyncio.get_running_loop()
        began = loop.time()
        clock.ahead = timedelta(seconds=2.5)  # the loop's clock had fallen behind
        await until(lambda: recorder.calls != [])  # the fault is being injected
        took = loop.time() - began
        await campaigns.stop(campaign.id)
        return took

    took = with_campaigns(database, recorder, work, now=clock)

    assert took < 2  # a 3 s gap by the loop's clock; the ground truth's ran out 0.5 s later


def test_campaigns_left_by_a_controller_that_died_are_aborted(
    database: Database, recorder: Recorder
) -> None:
    database.execute(
        "INSERT INTO chaos.campaigns"
        " (seed, scenarios, gap_min_s, gap_max_s, plan, started_at, planned_end, status)"
        " VALUES (1, '[]', 1, 1, '{}', now(), now(), 'running'),"
        "        (2, '[]', 1, 1, '{}', now(), now(), 'ended')"
    )

    aborted = with_campaigns(database, recorder, lambda campaigns, _: campaigns.abort_leftovers())

    assert aborted == [1]
    rows = database.rows(
        "SELECT status, ended_at IS NOT NULL AS ended FROM chaos.campaigns ORDER BY id"
    )
    assert rows == [{"status": "aborted", "ended": True}, {"status": "ended", "ended": False}]
