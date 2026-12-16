"""Each named fault asks the right target for the right thing, and heals what it broke."""

import asyncio

import pytest

from chaos_controller.scenarios import SCENARIOS
from chaos_testing import Recorder

TOXIC = "/proxies/orders-db/toxics/chaos_latency"


@pytest.mark.parametrize(
    ("name", "injected", "healed"),
    [
        (
            "db_outage",
            [("toxiproxy", "POST", "/proxies/orders-db")],
            [("toxiproxy", "POST", "/proxies/orders-db"), ("toxiproxy", "DELETE", TOXIC)],
        ),
        (
            "db_latency",
            [("toxiproxy", "DELETE", TOXIC), ("toxiproxy", "POST", "/proxies/orders-db/toxics")],
            [("toxiproxy", "POST", "/proxies/orders-db"), ("toxiproxy", "DELETE", TOXIC)],
        ),
        (
            "payments_crash",
            [("docker", "crash", "shop-payments")],
            [("docker", "ensure_running", "shop-payments")],
        ),
        (
            "error_spike",
            [("shop-orders", "PUT", "/admin/faults")],
            [("shop-orders", "DELETE", "/admin/faults")],
        ),
        (
            "memory_leak",
            [("shop-storefront", "PUT", "/admin/faults")],
            [("shop-storefront", "DELETE", "/admin/faults")],
        ),
        (
            "slow_payments",
            [("shop-payments", "PUT", "/admin/faults")],
            [("shop-payments", "DELETE", "/admin/faults")],
        ),
    ],
)
def test_each_scenario_acts_on_its_target(
    recorder: Recorder,
    name: str,
    injected: list[tuple[str, str, str]],
    healed: list[tuple[str, str, str]],
) -> None:
    scenario = SCENARIOS[name]
    targets = recorder.targets()

    asyncio.run(scenario.inject(targets, 60))
    assert recorder.made() == injected
    asyncio.run(scenario.heal(targets))
    assert recorder.made() == healed


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("db_outage", {"enabled": False}),
        (
            "db_latency",
            {
                "name": "chaos_latency",
                "type": "latency",
                "stream": "downstream",
                "toxicity": 1.0,
                "attributes": {"latency": 500, "jitter": 100},
            },
        ),
        ("error_spike", {"duration_s": 60, "error_rate": 0.3}),
        ("memory_leak", {"duration_s": 60, "leak_mb_per_s": 2}),
        ("slow_payments", {"duration_s": 60, "latency_ms": 2000}),
    ],
)
def test_what_each_scenario_sends(recorder: Recorder, name: str, body: dict[str, object]) -> None:
    asyncio.run(SCENARIOS[name].inject(recorder.targets(), 60))

    assert recorder.calls[-1].body == body


def test_a_hook_fault_switches_itself_off_even_if_the_controller_is_gone(
    recorder: Recorder,
) -> None:
    asyncio.run(SCENARIOS["error_spike"].inject(recorder.targets(), 45))

    assert recorder.calls[-1].body["duration_s"] == 45


def test_the_hooks_send_the_fault_token_and_toxiproxy_needs_none(recorder: Recorder) -> None:
    targets = recorder.targets()

    asyncio.run(targets.hooks["shop-orders"].clear())
    asyncio.run(targets.toxiproxy.heal())

    assert [call.authorization for call in recorder.calls] == [
        "Bearer test-fault-token-0123456789",
        None,
        None,
    ]


def test_the_ground_truth_records_each_scenarios_settings() -> None:
    assert {name: scenario.params for name, scenario in SCENARIOS.items()} == {
        "db_outage": {},
        "db_latency": {"latency_ms": 500, "jitter_ms": 100},
        "payments_crash": {"every_s": 15.0},
        "error_spike": {"error_rate": 0.3},
        "memory_leak": {"leak_mb_per_s": 2},
        "slow_payments": {"latency_ms": 2000},
    }
