"""The named faults. Each scenario knows how to start its fault and how to heal it; the
runner (faults.py) decides when.

| Scenario         | Target          | What happens                                        |
| ---------------- | --------------- | --------------------------------------------------- |
| db_outage        | orders-db       | Toxiproxy cuts shop-orders off its database         |
| db_latency       | orders-db       | Toxiproxy delays every answer of the database       |
| payments_crash   | shop-payments   | killed and started again, every few seconds         |
| error_spike      | shop-orders     | a share of its requests fail (fault hook)           |
| memory_leak      | shop-storefront | it leaks memory until its memory limit kills it      |
| slow_payments    | shop-payments   | every payment request is slow (fault hook)          |
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from chaos_controller.backend import Backend
from chaos_controller.targets import Hooks, Toxiproxy


@dataclass(frozen=True)
class Targets:
    """Everything a scenario can act through."""

    toxiproxy: Toxiproxy
    hooks: Mapping[str, Hooks]  # by service name
    backend: Backend


@dataclass(frozen=True)
class Scenario:
    """A named fault. Subclasses say how to start, repeat and heal it."""

    name: str
    target: str  # what it acts on, as recorded in the ground truth
    description: str
    duration_s: int  # the default length
    # If set, `repeat` runs every so many seconds while the fault lasts.
    every_s: float | None = field(default=None, kw_only=True)

    @property
    def params(self) -> dict[str, Any]:
        """The fault's settings, as recorded in the ground truth."""
        return {}

    async def inject(self, targets: Targets, duration_s: int) -> None:
        raise NotImplementedError

    async def repeat(self, targets: Targets) -> None:
        """Runs every `every_s` seconds after `inject`, while the fault lasts."""

    async def heal(self, targets: Targets) -> None:
        raise NotImplementedError


@dataclass(frozen=True)
class DatabaseOutage(Scenario):
    async def inject(self, targets: Targets, duration_s: int) -> None:
        await targets.toxiproxy.disable()

    async def heal(self, targets: Targets) -> None:
        await targets.toxiproxy.heal()


@dataclass(frozen=True)
class DatabaseLatency(Scenario):
    latency_ms: int = field(kw_only=True)
    jitter_ms: int = field(kw_only=True)

    @property
    def params(self) -> dict[str, Any]:
        return {"latency_ms": self.latency_ms, "jitter_ms": self.jitter_ms}

    async def inject(self, targets: Targets, duration_s: int) -> None:
        await targets.toxiproxy.add_latency(self.latency_ms, self.jitter_ms)

    async def heal(self, targets: Targets) -> None:
        await targets.toxiproxy.heal()


@dataclass(frozen=True)
class CrashLoop(Scenario):
    """The service crashes at once, then again every `every_s` seconds."""

    async def inject(self, targets: Targets, duration_s: int) -> None:
        await self.repeat(targets)

    async def repeat(self, targets: Targets) -> None:
        await asyncio.to_thread(targets.backend.crash, self.target)

    async def heal(self, targets: Targets) -> None:
        await asyncio.to_thread(targets.backend.ensure_running, self.target)

    @property
    def params(self) -> dict[str, Any]:
        return {"every_s": self.every_s}


@dataclass(frozen=True)
class HookFault(Scenario):
    """A fault switched on in a shop service through its fault hooks."""

    error_rate: float = field(default=0.0, kw_only=True)
    latency_ms: int = field(default=0, kw_only=True)
    leak_mb_per_s: int = field(default=0, kw_only=True)

    @property
    def params(self) -> dict[str, Any]:
        settings = {
            "error_rate": self.error_rate,
            "latency_ms": self.latency_ms,
            "leak_mb_per_s": self.leak_mb_per_s,
        }
        return {name: value for name, value in settings.items() if value}

    async def inject(self, targets: Targets, duration_s: int) -> None:
        await targets.hooks[self.target].set(duration_s=duration_s, **self.params)

    async def heal(self, targets: Targets) -> None:
        await targets.hooks[self.target].clear()


SCENARIOS: dict[str, Scenario] = {
    scenario.name: scenario
    for scenario in (
        DatabaseOutage("db_outage", "orders-db", "shop-orders loses its database (Toxiproxy)", 60),
        DatabaseLatency(
            "db_latency",
            "orders-db",
            "every answer of the database is late (Toxiproxy)",
            120,
            latency_ms=500,
            jitter_ms=100,
        ),
        CrashLoop(
            "payments_crash",
            "shop-payments",
            "shop-payments is killed, then started again, again and again (Docker API)",
            60,
            every_s=15.0,
        ),
        HookFault(
            "error_spike",
            "shop-orders",
            "a share of its requests fail (fault hook)",
            120,
            error_rate=0.3,
        ),
        # The storefront's memory limit is 192 MB (docker-compose.yml): at 2 MB a second,
        # the out-of-memory kill comes about a minute in.
        HookFault(
            "memory_leak",
            "shop-storefront",
            "it leaks memory until its memory limit kills it (fault hook)",
            120,
            leak_mb_per_s=2,
        ),
        HookFault(
            "slow_payments",
            "shop-payments",
            "every payment is slow (fault hook)",
            120,
            latency_ms=2000,
        ),
    )
}
