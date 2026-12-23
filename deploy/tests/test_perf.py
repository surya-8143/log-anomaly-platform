"""The pipeline under load (task 8.2, ADR 0074): the rate of log lines where log-ingestor
and the detector stop keeping up, then the API's latency on what they stored (ADR 0076),
measured on this machine.

The stack runs as its own Compose project, log-anomaly-perf: the end-to-end test's
isolation (ADR 0045: no fixed ports, none of .env's settings, no Discord) and
deploy/perf/compose.yml's k6. k6 (loadtest/src/ingest.ts) sends the recorded busy minute's
traces into logs.raw through Redpanda's HTTP Proxy at rising rates, and reads the
services' metrics while it does; this test samples `docker stats` beside it. Then
platform-api starts, and k6 (loadtest/src/api.ts) asks it the dashboard's reads at rising
rates, as the demo viewer. Each run is one row a step, written to
docs/results/performance.json and docs/results/performance.md.

It takes about 25 minutes and much of Docker's memory, so pytest leaves it out unless
asked (`-m perf`): `task perf` runs it, on the laptop only (its numbers describe the
machine). Stop the everyday stack first (`task down`): they would share the CPU. The
quick checks of its settings and its sums always run.
"""

import json
import os
import platform
import re
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import pytest

from deploy_testing import ROOT
from stack_testing import (
    ADMIN,
    COMPOSE_FILE,
    COUNTS_SQL,
    TEST_FILE,
    Project,
    Stack,
    environment,
    fixed_ports,
)

PROJECT = "log-anomaly-perf"
PERF = Project(
    PROJECT,
    files=(COMPOSE_FILE, TEST_FILE, ROOT / "deploy" / "perf" / "compose.yml"),
    profiles=("pipeline", "detector", "api", "perf"),
)
# What the test starts; Compose adds what they depend on. No shop, no Collector: k6 is
# the only source of lines.
SERVICES = ("log-ingestor", "detector", "correlator")
# Started after the lines are in, so that the API's live feed does not read them while
# the pipeline is measured. chaos-migrate first, as a job (`up --wait` takes a container
# that exits, even with 0, for a failure): it makes the chaos tables, which the drift
# chart and an incident's page read (empty here: no faults).
API_JOB, API_SERVICE = "chaos-migrate", "platform-api"
RESULTS = ROOT / "loadtest" / "results"  # k6's summaries (gitignored)
MEASURED = ROOT / "docs" / "results" / "performance.json"
REPORT = ROOT / "docs" / "results" / "performance.md"
# A consumer keeps up with a step while its lag grows by no more than this share of the
# lines it is offered (its lag, sampled every 5 s, fitted by least squares).
LAG_SHARE = 0.05
K6_TIMEOUT_S = 40 * 60  # 6 steps of 2 minutes, up to 10 minutes to catch up, and room
STATS_EVERY_S = 15.0
# The services whose CPU and memory the page shows, in this order.
WATCHED = ("redpanda", "log-ingestor", "detector", "platform-db", "correlator", "k6")
API_WATCHED = ("platform-api", "platform-db", "k6")
# A rate is fast enough for the API while every route's p95 is within this, and no
# request failed or could not start (ADR 0076).
P95_TARGET_MS = 300.0
API_SETTLE_S = 10  # the start of an API step, left out of its CPU and memory


@dataclass(frozen=True)
class Step:
    """One step of the ingestion test, in lines a second unless said otherwise."""

    rate: int  # asked for
    sent: float  # what Redpanda took
    failed: int  # sends refused (whole requests)
    dropped: int  # sends k6 could not start in time
    send_p95_ms: float
    ingestor: float  # what log-ingestor read from logs.raw
    ingestor_lag_growth: float
    ingestor_lag: float  # lines left to read at the step's end
    detector: float  # what the detector read from logs.parsed
    detector_lag_growth: float
    detector_lag: float
    # Each service's CPU (% of one core, averaged) and memory (MB, the most) in the step.
    cpu: dict[str, float] = field(default_factory=dict)
    memory_mb: dict[str, float] = field(default_factory=dict)

    @property
    def ingestor_keeps_up(self) -> bool:
        return keeps_up(self.sent, self.ingestor_lag_growth)

    @property
    def detector_keeps_up(self) -> bool:
        """Against what log-ingestor passed on, which is all it was offered."""
        return keeps_up(self.ingestor, self.detector_lag_growth)


def keeps_up(offered: float, lag_growth: float) -> bool:
    return lag_growth <= LAG_SHARE * offered


@dataclass(frozen=True)
class ApiStep:
    """One step of the API's latency test: requests a second, times in milliseconds."""

    rate: int  # asked for, all routes together
    sent: float  # requests started
    failed: int  # answers other than 200, and requests with no answer
    dropped: int  # requests k6 could not start in time
    p95_ms: float  # of every request of the step
    p95_by_route_ms: dict[str, float]  # the routes that were asked
    failed_by_route: dict[str, int]
    cpu: dict[str, float] = field(default_factory=dict)
    memory_mb: dict[str, float] = field(default_factory=dict)

    @property
    def fast_enough(self) -> bool:
        """Every route's p95 within the target, and nothing failed or dropped."""
        return (
            bool(self.p95_by_route_ms)
            and self.failed == 0
            and self.dropped == 0
            and max(self.p95_by_route_ms.values()) <= P95_TARGET_MS
        )


def api_steps_of(measured: dict[str, Any]) -> list[ApiStep]:
    """The steps, from what api.ts's handleSummary wrote. A route with no requests (it
    needs an ID the stored data did not have) is left out: k6 gives it zeros."""
    metrics = measured["summary"]["metrics"]
    step_s = float(measured["stepS"])
    steps = []
    for rate in measured["rates"]:
        tag = f"step:{rate}"
        asked = [
            route
            for route in measured["routes"]
            if (stat_of(metrics, "http_reqs", f"{tag},name:{route}", "count") or 0) > 0
        ]
        p95 = {
            route: stat_of(metrics, "http_req_duration", f"{tag},name:{route}", "p(95)") or 0.0
            for route in asked
        }
        failed = {
            route: int(stat_of(metrics, "api_failed", f"{tag},name:{route}", "count") or 0)
            for route in p95
        }
        steps.append(
            ApiStep(
                rate=int(rate),
                sent=(stat_of(metrics, "http_reqs", tag, "count") or 0.0) / step_s,
                failed=int(stat_of(metrics, "api_failed", tag, "count") or 0),
                dropped=int(
                    stat_of(metrics, "dropped_iterations", f"scenario:api_{rate}", "count") or 0
                ),
                p95_ms=stat_of(metrics, "http_req_duration", tag, "p(95)") or 0.0,
                p95_by_route_ms=p95,
                failed_by_route=failed,
            )
        )
    return steps


def steps_of(measured: dict[str, Any]) -> list[Step]:
    """The steps, from what ingest.ts's handleSummary wrote."""
    metrics = measured["summary"]["metrics"]
    step_s = float(measured["stepS"])

    def value(name: str, selector: str, stat: str) -> float:
        return stat_of(metrics, name, selector, stat) or 0.0

    steps = []
    for rate in measured["rates"]:
        tag = f"step:{rate}"
        lines = value("lines_sent", tag, "count")
        messages = value("messages_sent", tag, "count")
        # log-ingestor's lag is in messages; a message held this many lines on average.
        per_message = lines / messages if messages else 0.0
        steps.append(
            Step(
                rate=int(rate),
                sent=lines / step_s,
                failed=int(value("sends_failed", tag, "count")),
                dropped=int(value("dropped_iterations", f"scenario:lines_{rate}", "count")),
                send_p95_ms=value("http_req_duration", tag, "p(95)"),
                ingestor=value("ingestor_lines_per_s", tag, "avg"),
                ingestor_lag_growth=value("ingestor_lag_growth_messages_per_s", tag, "avg")
                * per_message,
                ingestor_lag=value("ingestor_lag_messages", tag, "avg") * per_message,
                detector=value("detector_lines_per_s", tag, "avg"),
                detector_lag_growth=value("detector_lag_growth_lines_per_s", tag, "avg"),
                detector_lag=value("detector_lag_lines", tag, "avg"),
            )
        )
    return steps


def stat_of(metrics: dict[str, Any], name: str, selector: str, stat: str) -> float | None:
    """One value of a k6 summary's submetric (`name{selector}`), if it has it."""
    found = metrics.get(f"{name}{{{selector}}}", {}).get("values", {}).get(stat)
    return float(found) if found is not None else None


def drain_of(measured: dict[str, Any]) -> dict[str, float]:
    """After the last step: when each consumer caught up (-1: not in time), and what the
    detector still had to read then."""
    metrics = measured["summary"]["metrics"]

    def value(name: str) -> float:
        found = metrics.get(f"{name}{{step:drain}}", {}).get("values", {}).get("avg")
        return float(found) if found is not None else -1.0

    return {
        "ingestor_s": value("ingestor_drain_s"),
        "detector_s": value("detector_drain_s"),
        "detector_left": value("detector_lag_left_lines"),
    }


@dataclass(frozen=True)
class Usage:
    """One `docker stats` reading of one container."""

    at_s: float  # since k6 started
    service: str
    cpu: float  # % of one core
    memory_mb: float


_UNITS = {"B": 1 / 2**20, "KiB": 1 / 2**10, "MiB": 1.0, "GiB": 2**10}


def usage_of(line: str, at_s: float) -> Usage | None:
    """A `docker stats` line (name, CPU %, memory) of this project's containers."""
    name, _, rest = line.partition("\t")
    if not name.startswith(f"{PROJECT}-"):
        return None
    cpu, _, memory = rest.partition("\t")
    # log-anomaly-perf-detector-1; k6's own is log-anomaly-perf-k6-run-<id>.
    service = re.sub(r"-run-\w+$|-\d+$", "", name.removeprefix(f"{PROJECT}-"))
    used = re.match(r"([\d.]+)\s*([KMG]?i?B)", memory)
    if used is None:
        return None
    return Usage(
        at_s=at_s,
        service=service,
        cpu=float(cpu.rstrip("%") or 0),
        memory_mb=float(used[1]) * _UNITS.get(used[2], 1.0),
    )


def with_usage[S: (Step, ApiStep)](
    steps: list[S], usage: list[Usage], step_s: float, settle_s: float
) -> list[S]:
    """Each step with the CPU (averaged) and memory (the most) its settled part used."""
    placed = []
    for i, step in enumerate(steps):
        inside = [u for u in usage if i * step_s + settle_s <= u.at_s < (i + 1) * step_s]
        cpu: dict[str, list[float]] = {}
        memory: dict[str, float] = {}
        for u in inside:
            cpu.setdefault(u.service, []).append(u.cpu)
            memory[u.service] = max(memory.get(u.service, 0.0), u.memory_mb)
        averages = {name: sum(values) / len(values) for name, values in cpu.items()}
        placed.append(replace(step, cpu=averages, memory_mb=memory))
    return placed


class StatsSampler:
    """`docker stats` every STATS_EVERY_S in a thread, while k6 runs."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.usage: list[Usage] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def __enter__(self) -> "StatsSampler":
        self.started = time.monotonic()
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(timeout=30)

    def _sample(self) -> None:
        while not self._stop.wait(STATS_EVERY_S):
            at_s = time.monotonic() - self.started
            result = subprocess.run(
                ["docker", "stats", "--no-stream", "--format",  # noqa: S607
                 "{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}"],
                capture_output=True, encoding="utf-8", check=False, timeout=60,
            )  # fmt: skip
            for line in result.stdout.splitlines():
                if (found := usage_of(line, at_s)) is not None:
                    self.usage.append(found)


def capacity[S: (Step, ApiStep)](steps: list[S], kept: str) -> S | None:
    """The highest step that held (`kept`: a property's name, such as a consumer keeping
    up or the API being fast enough), if any."""
    held = [step for step in steps if getattr(step, kept)]
    return max(held, key=lambda step: step.rate) if held else None


def number(value: float) -> str:
    return f"{value:,.0f}"


def render(measured: dict[str, Any]) -> str:
    """docs/results/performance.md, from docs/results/performance.json."""
    ingest = measured["ingest"]
    steps = [Step(**step) for step in ingest["steps"]]
    machine = measured["machine"]
    drain = ingest["drain"]
    measuring_s = ingest["step_s"] - ingest["settle_s"]
    lines = [
        "# Performance",
        "",
        "Measured by `task perf` (`deploy/tests/test_perf.py`, [ADR 0074]"
        "(../adr/0074-load-tests.md), [ADR 0076](../adr/0076-api-latency-test.md)) on"
        f" {measured['date']}, on {machine['os']} with"
        f" {machine['cpus']} CPUs and {machine['memory_gb']:.1f} GB for Docker, and"
        f" {machine['other_containers']} other containers running. The numbers describe"
        " this machine, not the code alone.",
        "",
        "## Ingestion capacity",
        "",
        "k6 sent the recorded busy minute's traces (ADR 0044) into `logs.raw` through"
        " Redpanda's HTTP Proxy, as the Collector writes them, about"
        f" {ingest['lines_per_send']:.0f} lines a request, at each rate for"
        f" {ingest['step_s']} s. Each consumer's lag was read every 5 s over the step's last"
        f" {measuring_s} s and fitted with a line. A consumer keeps up while its lag grows by"
        f" no more than {LAG_SHARE:.0%} of the lines it is offered. The detector is offered"
        " what log-ingestor passed on. Busy normal traffic is about 10 lines a second.",
        "",
        f"- **log-ingestor** kept up to {_rate(capacity(steps, 'ingestor_keeps_up'))};"
        f" the most it read in a step was {number(max(s.ingestor for s in steps))} lines a"
        f" second. {_caught_up(drain['ingestor_s'])}",
        f"- **The detector** kept up to {_rate(capacity(steps, 'detector_keeps_up'))};"
        f" the most it read in a step was {number(max(s.detector for s in steps))} lines a"
        f" second. {_caught_up(drain['detector_s'], drain['detector_left'])}",
        "",
        "Lines a second, and each consumer's lag growth in lines a second:",
        "",
        "| Asked | Redpanda took | Send p95 | log-ingestor read | Its lag grew | Keeps up"
        " | Detector read | Its lag grew | Keeps up |",
        "| ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | :---: |",
    ]
    for step in steps:
        lines.append(
            f"| {number(step.rate)} | {number(step.sent)} | {step.send_p95_ms:.0f} ms"
            f" | {number(step.ingestor)} | {number(step.ingestor_lag_growth)}"
            f" | {_yes(step.ingestor_keeps_up)} | {number(step.detector)}"
            f" | {number(step.detector_lag_growth)} | {_yes(step.detector_keeps_up)} |"
        )
    refused = sum(step.failed for step in steps)
    dropped = sum(step.dropped for step in steps)
    lines += [
        "",
        f"Requests Redpanda refused: {refused}. Requests k6 could not start in time: {dropped}.",
        "",
        f"CPU, in % of one core (averaged over each step's last {measuring_s} s;"
        " `docker stats` every 15 s), and the most memory each used:",
        "",
        "| Asked | " + " | ".join(WATCHED) + " |",
        "| ---: | " + " | ".join("---:" for _ in WATCHED) + " |",
    ]
    for step in steps:
        cells = [_usage(step, name) for name in WATCHED]
        lines.append(f"| {number(step.rate)} | " + " | ".join(cells) + " |")
    if "api" in measured:
        lines += ["", *api_section(measured["api"])]
    lines.append("")
    return "\n".join(lines)


def api_section(api: dict[str, Any]) -> list[str]:
    """The page's part on the API's latency."""
    steps = [ApiStep(**step) for step in api["steps"]]
    held = api["held"]
    routes = [r for r in api["routes"] if any(r in s.p95_by_route_ms for s in steps)]
    first = steps[0]
    slowest = max(first.p95_by_route_ms, key=lambda route: first.p95_by_route_ms[route])
    best = capacity(steps, "fast_enough")
    fast = (
        f"was fast enough up to **{number(best.rate)}** requests a second"
        if best
        else "was **not fast enough at any rate**"
    )
    lines = [
        "## API latency",
        "",
        f"After the ingestion test, platform-db held {_count(held['events'], 'log line')},"
        f" {_count(held['minutes'], 'scored minute')},"
        f" {_count(held['anomalies'], 'anomaly', 'anomalies')} and"
        f" {_count(held['incidents'], 'incident')}. k6 signed in once as the demo viewer"
        f" and asked the dashboard's reads in turn ({len(routes)} routes, each with the API's"
        f" defaults and the same share of the requests), at each rate for {api['step_s']} s."
        " It started each request on time, whether or not earlier ones had been answered,"
        " as many dashboards would. A rate is fast enough while every route's p95 is at most"
        f" {P95_TARGET_MS:.0f} ms and no request failed or was dropped.",
        "",
        f"- **platform-api** {fast}. At {number(first.rate)} a second,"
        f" its slowest route was `{slowest}`, with a p95 of"
        f" {first.p95_by_route_ms[slowest]:,.0f} ms.",
        *_waiting(steps),
        "",
        "Each route's p95 in ms, by rate (requests a second, all routes together); over"
        f" {P95_TARGET_MS:.0f} ms in bold:",
        "",
        "| Route | " + " | ".join(number(s.rate) for s in steps) + " |",
        "| --- | " + " | ".join("---:" for _ in steps) + " |",
    ]
    for route in routes:
        cells = [_ms(s.p95_by_route_ms.get(route)) for s in steps]
        lines.append(f"| `{route}` | " + " | ".join(cells) + " |")
    lines += [
        "| All | " + " | ".join(_ms(s.p95_ms) for s in steps) + " |",
        "| Started a second | " + " | ".join(number(s.sent) for s in steps) + " |",
        "| Failed | " + " | ".join(number(s.failed) for s in steps) + " |",
        "| Dropped | " + " | ".join(number(s.dropped) for s in steps) + " |",
        "| Fast enough | " + " | ".join(_yes(s.fast_enough) for s in steps) + " |",
        "",
        "CPU, in % of one core (averaged over each step but its first"
        f" {API_SETTLE_S} s), and the most memory each used:",
        "",
        "| Asked | " + " | ".join(API_WATCHED) + " |",
        "| ---: | " + " | ".join("---:" for _ in API_WATCHED) + " |",
    ]
    for step in steps:
        cells = [_usage(step, name) for name in API_WATCHED]
        lines.append(f"| {number(step.rate)} | " + " | ".join(cells) + " |")
    return lines


def _count(n: float, one: str, many: str | None = None) -> str:
    return f"{number(n)} {one if n == 1 else (many or one + 's')}"


def _waiting(steps: list[ApiStep]) -> list[str]:
    """A line on the most requests k6 could start, if it ever had to drop some."""
    if not any(step.dropped for step in steps):
        return []
    most = max(steps, key=lambda step: step.sent)
    return [
        f"- k6 could start at most {number(most.sent)} requests a second (asked for"
        f" {number(most.rate)}). Past that, all its 200 open requests were waiting for answers,"
        " and it dropped the rest."
    ]


def _ms(value: float | None) -> str:
    if value is None:
        return "-"
    text = f"{value:,.0f}"
    return f"**{text}**" if value > P95_TARGET_MS else text


def _rate(step: Step | None) -> str:
    return (
        f"**{number(step.rate)}** lines a second" if step is not None else "**none** of the steps"
    )


def _yes(kept: bool) -> str:
    return "yes" if kept else "**no**"


def _caught_up(seconds: float, left: float = 0) -> str:
    if 0 <= seconds < 5:  # caught up at the first readings: within one refresh of its lag
        return "After the last step it had nothing left to read."
    if seconds >= 0:
        return f"After the last step it caught up in {seconds:.0f} s."
    return (
        f"After the last step it had not caught up within 10 minutes ({number(left)} lines left)."
    )


def _usage(step: Step | ApiStep, name: str) -> str:
    if name not in step.cpu:
        return "-"
    return f"{step.cpu[name]:.0f} % ({step.memory_mb.get(name, 0):.0f} MB)"


def machine() -> dict[str, Any]:
    """What the numbers were measured on: Docker's CPUs and memory, and what else ran."""
    info = subprocess.run(
        ["docker", "info", "--format", "{{.NCPU}} {{.MemTotal}}"],  # noqa: S607
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout.split()
    running = subprocess.run(
        ["docker", "ps", "--format", '{{.Label "com.docker.compose.project"}}'],  # noqa: S607
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout.splitlines()
    return {
        "os": f"{platform.system()} {platform.release()}",
        "cpus": int(info[0]),
        "memory_gb": int(info[1]) / 2**30,
        "other_containers": sum(1 for project in running if project != PROJECT),
    }


def check_isolated(stack: Stack) -> None:
    """Before anything starts: the project is the test's own, nothing is published on a
    fixed port, no Discord webhook got in, the detector needs no MLflow, and the API's
    secrets are the run's own. No value is ever shown."""
    config = json.loads(stack.compose("config", "--format", "json"))
    services = config["services"]
    environments = {name: service.get("environment") or {} for name, service in services.items()}
    problems = []
    if config["name"] != PROJECT:
        problems.append(f"the project is {config['name']}, not {PROJECT}")
    if fixed := fixed_ports(services):
        problems.append(f"published on fixed ports: {', '.join(fixed)}")
    if environments["correlator"].get("DISCORD_WEBHOOK_URL"):
        problems.append("a Discord webhook got in: DISCORD_WEBHOOK_URL must stay empty")
    if environments["detector"].get("MODELS_FROM") != "folders":
        problems.append("the detector would load MLflow's champion, not the repo's copy")
    if "mlflow" in services:
        problems.append("MLflow would run")
    api = environments["platform-api"]
    if api.get("JWT_SECRET") != stack.env["JWT_SECRET"]:
        problems.append("a JWT_SECRET other than the test's own got in")
    if api.get("FAULT_TOKEN") != stack.env["FAULT_TOKEN"]:
        problems.append("a FAULT_TOKEN other than the test's own got in")
    admin = environments["api-migrate"]
    if (admin.get("API_ADMIN_USERNAME"), admin.get("API_ADMIN_PASSWORD")) != (
        ADMIN,
        stack.env["API_ADMIN_PASSWORD"],
    ):
        problems.append("an admin account other than the test's own got in")
    expected = PERF.settings()["PLATFORM_DB_PASSWORD"]
    if environments["platform-db"].get("POSTGRES_PASSWORD") != expected:
        problems.append("platform-db's password is not e2e.env's")
    if problems:
        pytest.fail("the load tests' stack is not isolated: " + "; ".join(problems))


@pytest.mark.usefixtures("docker", "busy_environment")
def test_the_perf_project_takes_nothing_from_the_users_settings() -> None:
    check_isolated(Stack(PERF, environment(PERF)))


STEP = Step(
    rate=1000,
    sent=1000.0,
    failed=0,
    dropped=0,
    send_p95_ms=12.0,
    ingestor=990.0,
    ingestor_lag_growth=4.0,
    ingestor_lag=40.0,
    detector=985.0,
    detector_lag_growth=0.0,
    detector_lag=10.0,
)


def test_a_consumer_keeps_up_while_its_lag_does_not_grow() -> None:
    assert STEP.ingestor_keeps_up
    assert STEP.detector_keeps_up
    # 50 lines a second is 5 % of 1,000: still keeping up; 60 is not.
    assert Step(**(asdict(STEP) | {"ingestor_lag_growth": 50.0})).ingestor_keeps_up
    assert not Step(**(asdict(STEP) | {"ingestor_lag_growth": 60.0})).ingestor_keeps_up
    # The detector is judged against what log-ingestor passed on (990): 5 % is 49.5.
    assert not Step(**(asdict(STEP) | {"detector_lag_growth": 50.0})).detector_keeps_up
    assert Step(
        **(asdict(STEP) | {"ingestor": 2000.0, "detector_lag_growth": 50.0})
    ).detector_keeps_up
    # A lag that shrinks is catching up.
    assert Step(**(asdict(STEP) | {"ingestor_lag_growth": -300.0})).ingestor_keeps_up


SLOW = Step(**(asdict(STEP) | {"rate": 2000, "sent": 2000.0, "ingestor": 1200.0,
                               "ingestor_lag_growth": 800.0}))  # fmt: skip


def test_the_capacity_is_the_highest_step_kept_up_with() -> None:
    lower = Step(**(asdict(STEP) | {"rate": 500, "sent": 500.0}))
    assert capacity([lower, STEP, SLOW], "ingestor_keeps_up") == STEP
    assert capacity([SLOW], "ingestor_keeps_up") is None


def summary_of(rate: int, values: dict[str, dict[str, float]]) -> dict[str, Any]:
    """A k6 summary of one step, as handleSummary writes it."""
    metrics = {}
    for name, stats in values.items():
        selector = f"scenario:lines_{rate}" if name == "dropped_iterations" else f"step:{rate}"
        metrics[f"{name}{{{selector}}}"] = {"values": stats}
    return {"rates": [rate], "stepS": 100, "summary": {"metrics": metrics}}


def test_a_step_is_read_from_k6s_summary() -> None:
    measured = summary_of(
        500,
        {
            "lines_sent": {"count": 50_000},
            "messages_sent": {"count": 1_000},  # 50 lines a message
            "sends_failed": {"count": 2},
            "dropped_iterations": {"count": 3},
            "http_req_duration": {"p(95)": 21.5},
            "ingestor_lines_per_s": {"avg": 480.0},
            "ingestor_lag_growth_messages_per_s": {"avg": 0.5},
            "ingestor_lag_messages": {"avg": 4.0},
            "detector_lines_per_s": {"avg": 470.0},
            "detector_lag_growth_lines_per_s": {"avg": 1.0},
            "detector_lag_lines": {"avg": 30.0},
        },
    )

    (step,) = steps_of(measured)

    assert step == Step(
        rate=500,
        sent=500.0,
        failed=2,
        dropped=3,
        send_p95_ms=21.5,
        ingestor=480.0,
        ingestor_lag_growth=25.0,  # messages a second, in lines
        ingestor_lag=200.0,
        detector=470.0,
        detector_lag_growth=1.0,
        detector_lag=30.0,
    )


def test_a_missing_metric_reads_as_nothing() -> None:
    (step,) = steps_of(summary_of(250, {}))
    assert (step.sent, step.ingestor, step.ingestor_lag_growth) == (0.0, 0.0, 0.0)
    assert drain_of(summary_of(250, {})) == {
        "ingestor_s": -1.0,
        "detector_s": -1.0,
        "detector_left": -1.0,
    }


def test_docker_stats_are_read_for_this_projects_containers_only() -> None:
    assert usage_of("log-anomaly-perf-detector-1\t101.53%\t45.2MiB / 256MiB", 30.0) == Usage(
        30.0, "detector", 101.53, 45.2
    )
    k6 = usage_of("log-anomaly-perf-k6-run-3f2a9c81b0de\t12.00%\t1.5GiB / 1GiB", 1.0)
    assert k6 == Usage(1.0, "k6", 12.0, 1536.0)
    assert usage_of("log-anomaly-perf-platform-db-1\t0.00%\t900KiB / 7.7GiB", 0.0) == Usage(
        0.0, "platform-db", 0.0, 900 / 1024
    )
    assert usage_of("log-anomaly-platform-detector-1\t5.00%\t40MiB / 256MiB", 0.0) is None


def test_each_step_gets_the_usage_of_its_settled_part() -> None:
    usage = [
        Usage(10.0, "detector", 300.0, 50.0),  # step 1's start: left out
        Usage(30.0, "detector", 90.0, 60.0),
        Usage(90.0, "detector", 110.0, 70.0),
        Usage(130.0, "detector", 500.0, 80.0),  # step 2's start
        Usage(150.0, "detector", 100.0, 90.0),
    ]

    first, second = with_usage([STEP, SLOW], usage, step_s=120, settle_s=20)

    assert (first.cpu, first.memory_mb) == ({"detector": 100.0}, {"detector": 70.0})
    assert (second.cpu, second.memory_mb) == ({"detector": 100.0}, {"detector": 90.0})


def test_the_page_says_what_kept_up() -> None:
    measured = {
        "date": "2026-12-23",
        "machine": {"os": "Windows 11", "cpus": 10, "memory_gb": 7.8, "other_containers": 0},
        "ingest": {
            "lines_per_send": 200.7,
            "step_s": 120,
            "settle_s": 20,
            "drain": {"ingestor_s": 95.0, "detector_s": -1.0, "detector_left": 51_000.0},
            "steps": [
                asdict(
                    Step(
                        **(
                            asdict(STEP)
                            | {"cpu": {"detector": 99.6}, "memory_mb": {"detector": 61.0}}
                        )
                    )
                ),
                asdict(SLOW),
            ],
        },
    }

    page = render(measured)

    assert "**log-ingestor** kept up to **1,000** lines a second; the most it read" in page
    assert "the most it read in a step was 1,200 lines a second." in page
    assert "it caught up in 95 s" in page
    assert "not caught up within 10 minutes (51,000 lines left)" in page
    # The detector read 985 of the 1,200 lines log-ingestor passed on, its lag flat.
    assert "| 2,000 | 2,000 | 12 ms | 1,200 | 800 | **no** | 985 | 0 | yes |" in page
    assert "| 1,000 | - | - | 100 % (61 MB) | - | - | - |" in page
    assert "Requests Redpanda refused: 0." in page


def test_an_api_step_is_read_from_k6s_summary() -> None:
    metrics = {
        "http_reqs{step:50}": {"values": {"count": 3000}},
        "api_failed{step:50}": {"values": {"count": 2}},
        "dropped_iterations{scenario:api_50}": {"values": {"count": 1}},
        "http_req_duration{step:50}": {"values": {"p(95)": 40.5}},
        "http_reqs{step:50,name:health}": {"values": {"count": 1500}},
        "http_req_duration{step:50,name:health}": {"values": {"p(95)": 8.0}},
        "http_reqs{step:50,name:logs}": {"values": {"count": 1500}},
        "http_req_duration{step:50,name:logs}": {"values": {"p(95)": 120.0}},
        "api_failed{step:50,name:logs}": {"values": {"count": 2}},
        # Never asked (no incident was found): k6 still reports zeros.
        "http_reqs{step:50,name:incident}": {"values": {"count": 0}},
        "http_req_duration{step:50,name:incident}": {"values": {"p(95)": 0}},
    }
    measured = {
        "rates": [50],
        "stepS": 60,
        "routes": ["health", "logs", "incident"],
        "summary": {"metrics": metrics},
    }

    (step,) = api_steps_of(measured)

    assert step == ApiStep(
        rate=50,
        sent=50.0,
        failed=2,
        dropped=1,
        p95_ms=40.5,
        p95_by_route_ms={"health": 8.0, "logs": 120.0},  # no incident was asked: none found
        failed_by_route={"health": 0, "logs": 2},
    )


API_STEP = ApiStep(
    rate=25,
    sent=25.0,
    failed=0,
    dropped=0,
    p95_ms=50.0,
    p95_by_route_ms={"health": 10.0, "logs": 300.0},
    failed_by_route={"health": 0, "logs": 0},
)


def test_a_rate_is_fast_enough_while_every_route_is_within_the_target() -> None:
    assert API_STEP.fast_enough  # 300 ms is still within it
    assert not replace(API_STEP, p95_by_route_ms={"health": 10.0, "logs": 301.0}).fast_enough
    assert not replace(API_STEP, failed=1).fast_enough
    assert not replace(API_STEP, dropped=1).fast_enough
    assert not replace(API_STEP, p95_by_route_ms={}).fast_enough  # nothing was asked
    later = replace(API_STEP, rate=50)
    assert capacity([later, API_STEP, replace(API_STEP, rate=100, failed=3)], "fast_enough") == (
        later
    )


def test_the_page_shows_each_routes_p95_by_rate() -> None:
    slow = replace(
        API_STEP,
        rate=100,
        sent=97.5,
        dropped=3,
        p95_ms=900.0,
        p95_by_route_ms={"health": 20.0, "logs": 1234.0},
        cpu={"platform-api": 101.0},
        memory_mb={"platform-api": 150.0},
    )
    measured: dict[str, Any] = {
        "date": "2026-12-23",
        "machine": {"os": "Windows 11", "cpus": 10, "memory_gb": 7.8, "other_containers": 0},
        "ingest": {
            "lines_per_send": 150.0,
            "step_s": 120,
            "settle_s": 20,
            "drain": {"ingestor_s": 3.0, "detector_s": 3.0, "detector_left": 0.0},
            "steps": [asdict(STEP)],
        },
        "api": {
            "step_s": 60,
            "routes": ["health", "logs", "incident"],
            "held": {"events": 945_000, "minutes": 40, "anomalies": 120, "incidents": 1},
            "steps": [asdict(API_STEP), asdict(slow)],
        },
    }

    page = render(measured)

    assert "945,000 log lines, 40 scored minutes, 120 anomalies and 1 incident." in page
    assert "- k6 could start at most 98 requests a second (asked for 100)." in page
    assert "(2 routes, each" in page  # no incident was asked
    assert "**platform-api** was fast enough up to **25** requests a second." in page
    assert "its slowest route was `logs`, with a p95 of 300 ms." in page
    assert "| Route | 25 | 100 |" in page
    assert "| `logs` | 300 | **1,234** |" in page
    assert "| `incident`" not in page
    assert "| Started a second | 25 | 98 |" in page
    assert "| Dropped | 0 | 3 |" in page
    assert "| Fast enough | yes | **no** |" in page
    assert "| 100 | 101 % (150 MB) | - | - |" in page
    never = replace(API_STEP, failed=1)
    measured["api"]["steps"] = [asdict(never)]
    page = render(measured)
    assert "**platform-api** was **not fast enough at any rate**. At 25" in page
    assert "k6 could start at most" not in page  # it never had to drop a request


@pytest.fixture(scope="module")
def perf_stack(docker: None) -> Iterator[Stack]:
    """The stack, built and started, then removed with its volumes."""
    stack = Stack(PERF, environment(PERF))
    check_isolated(stack)
    stack.down()  # whatever an interrupted run left behind
    try:
        stack.compose(
            "up", "--detach", "--build", "--wait", "--wait-timeout", "600", *SERVICES,
            timeout_s=1800,
        )  # fmt: skip
        stack.connect_platform_db()
        yield stack
    finally:
        stack.down()


def k6(stack: Stack, script: str) -> tuple[dict[str, Any], list[Usage]]:
    """Run a k6 script in the project's k6 container: what its handleSummary wrote, and
    `docker stats` while it ran."""
    out = RESULTS / f"{script.removesuffix('.ts')}.json"
    RESULTS.mkdir(exist_ok=True)
    out.unlink(missing_ok=True)
    # When set, these shorten a run (to try the test itself).
    tries = ("PERF_RATES", "PERF_STEP_S", "PERF_API_RATES", "PERF_API_STEP_S")
    settings = [f"--env={name}" for name in tries if name in os.environ]
    with StatsSampler() as stats:
        result = stack.run(
            "run", "--rm", "-T", *settings, "k6", "run", "--quiet", f"/scripts/src/{script}",
            timeout_s=K6_TIMEOUT_S,
        )  # fmt: skip
    print(result.stdout[-3000:])
    if result.returncode != 0 or not out.exists():
        pytest.fail(
            f"k6 {script} failed ({result.returncode}):\n{result.stderr[-4000:]}"
            f"\n\n{stack.diagnosis()}"
        )
    found: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return found, stats.usage


@pytest.fixture(scope="module")
def flooded(perf_stack: Stack) -> dict[str, Any]:
    """The ingestion test, run once: what it measured. platform-db holds its lines after."""
    measured_by = machine()
    run, usage = k6(perf_stack, "ingest.ts")
    steps = with_usage(steps_of(run), usage, float(run["stepS"]), float(run["settleS"]))
    for step in steps:
        print(step)
    return {
        "date": datetime.now(UTC).date().isoformat(),
        "machine": measured_by,
        "ingest": {
            "lines_per_send": run["linesPerSend"],
            "step_s": run["stepS"],
            "settle_s": run["settleS"],
            "drain": drain_of(run),
            "steps": [asdict(step) for step in steps],
        },
    }


def write(measured: dict[str, Any]) -> None:
    MEASURED.write_text(json.dumps(measured, indent=2) + "\n", encoding="utf-8", newline="\n")
    REPORT.write_text(render(measured), encoding="utf-8", newline="\n")


@pytest.mark.perf
def test_the_pipelines_capacity(flooded: dict[str, Any]) -> None:
    write(flooded)
    steps = [Step(**step) for step in flooded["ingest"]["steps"]]

    # The measurement means something only if every request of the first step reached
    # Redpanda and both consumers kept up with it.
    first = steps[0]
    assert first.failed == 0, f"Redpanda refused {first.failed} sends at {first.rate} lines/s"
    assert first.ingestor_keeps_up, first
    assert first.detector_keeps_up, first


@pytest.mark.perf
def test_the_apis_latency(perf_stack: Stack, flooded: dict[str, Any]) -> None:
    ((events, minutes, anomalies, incidents, _),) = perf_stack.query(COUNTS_SQL)
    perf_stack.compose("run", "--rm", "--build", API_JOB, timeout_s=900)
    perf_stack.compose(
        "up", "--detach", "--build", "--wait", "--wait-timeout", "300", API_SERVICE,
        timeout_s=1200,
    )  # fmt: skip
    run, usage = k6(perf_stack, "api.ts")
    steps = with_usage(api_steps_of(run), usage, float(run["stepS"]), API_SETTLE_S)
    for step in steps:
        print(step)
    held = {"events": events, "minutes": minutes, "anomalies": anomalies, "incidents": incidents}
    write(
        flooded
        | {
            "api": {
                "step_s": run["stepS"],
                "routes": run["routes"],
                "held": held,
                "steps": [asdict(step) for step in steps],
            }
        }
    )

    # The measurement means something only if the API answered every request of the
    # lowest rate, on every route, and there were lines to read.
    first = steps[0]
    assert events > 0, "platform-db held no log lines"
    assert (first.failed, first.dropped) == (0, 0), first
    assert set(first.p95_by_route_ms) >= set(run["routes"]) - {"incident", "logs_of_a_trace"}
