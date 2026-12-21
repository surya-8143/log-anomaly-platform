"""The platform end to end (task 5.7, ADR 0045): the whole stack in Compose, a database
outage injected through chaos-controller, and the incident it must open in platform-db.

The stack runs as its own Compose project, log-anomaly-e2e (deploy/e2e/compose.yml): its
own containers, network and volumes, nothing on a fixed port, so it can run next to the
everyday stack. Its detector runs the copy of the deployed models (ADR 0044), and it gets
none of .env's settings: no Discord webhook, and a new random FAULT_TOKEN.

The end-to-end test takes about 8 minutes and the whole stack's memory, so pytest leaves
it out unless asked (`-m e2e`, the root pyproject's addopts): `task test:e2e` runs it, and
so does CI's e2e job. The check of the project's settings is quick and always runs.
"""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, LiteralString

import psycopg
import pytest

from deploy_testing import ROOT

PROJECT = "log-anomaly-e2e"
FILES = (ROOT / "docker-compose.yml", ROOT / "deploy" / "e2e" / "compose.yml")
ENV_FILE = ROOT / "deploy" / "e2e" / "e2e.env"
PROFILES = ("shop", "pipeline", "chaos", "detector")
# What the test starts; Compose adds what they depend on (not Redpanda Console or MLflow).
SERVICES = (
    "shop-traffic",
    "otel-collector",
    "log-ingestor",
    "chaos-controller",
    "detector",
    "correlator",
)
FAULT = "db_outage"
FAULT_S = 60
MARGIN_S = 120  # a fault's effects count until this long after its end (ADR 0043)
# Scored minutes before the fault. The stack's own start can open an incident (three
# services starting at once look like a crash: docs/runbooks/chaos-eval.md); by the third
# scored minute it has been opened if it is coming, and the test waits for it to resolve,
# so that the fault's anomalies open an incident of their own rather than join that one.
SCORED_FIRST = 3
POLL_S = 5.0


@dataclass
class Stack:
    """The end-to-end project, driven through `docker compose`."""

    env: dict[str, str]
    database_url: str = ""

    def run(self, *args: str, timeout_s: float = 300) -> subprocess.CompletedProcess[str]:
        options = ["--project-name", PROJECT, "--env-file", str(ENV_FILE)]
        for path in FILES:
            options += ["--file", str(path)]
        for profile in PROFILES:
            options += ["--profile", profile]
        return compose_command([*options, *args], self.env, timeout_s)

    def compose(self, *args: str, timeout_s: float = 300) -> str:
        """Run `docker compose` on the project; its output. Fails the test if it fails."""
        result = self.run(*args, timeout_s=timeout_s)
        if result.returncode != 0:
            pytest.fail(
                f"docker compose {' '.join(args)} failed ({result.returncode}):\n"
                f"{result.stderr[-4000:]}"
            )
        return result.stdout

    def down(self) -> None:
        """Remove the project's containers, network and volumes (only this project's)."""
        self.compose("down", "--volumes", "--remove-orphans", "--timeout", "10")

    def query(self, sql: LiteralString, **params: Any) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.database_url, connect_timeout=10) as connection:
            return connection.execute(sql, params or None).fetchall()

    def diagnosis(self) -> str:
        """What the stack is doing, for a failure's message: its containers, what
        platform-db holds and the last lines of the services that judge."""
        parts = [self.run("ps", "--all", "--format", "{{.Service}}: {{.Status}}").stdout]
        try:
            ((events, minutes, anomalies, incidents, opened),) = self.query(COUNTS_SQL)
            parts.append(
                f"log events {events}, scored minutes {minutes}, anomalies {anomalies},"
                f" incidents {incidents} ({opened} open)"
            )
        except psycopg.Error as error:
            parts.append(f"platform-db: {type(error).__name__}")
        services = ("log-ingestor", "detector", "correlator", "chaos-controller")
        parts.append(self.run("logs", "--no-color", "--tail", "25", *services).stdout)
        return "\n".join(parts)


COUNTS_SQL = """
SELECT (SELECT count(*) FROM log_events),
       (SELECT count(DISTINCT start_at) FROM detector.window_scores),
       (SELECT count(*) FROM detector.anomalies),
       (SELECT count(*) FROM incidents.incidents),
       (SELECT count(*) FROM incidents.incidents WHERE status = 'open')
"""

READY_SQL = """
SELECT count(DISTINCT start_at) >= %(scored)s
       AND NOT EXISTS (SELECT 1 FROM incidents.incidents WHERE status = 'open')
FROM detector.window_scores
"""

FAULT_SQL = "SELECT id, status, started_at FROM chaos.faults ORDER BY id DESC LIMIT 1"

# The anomalies whose lines' time meets the fault's span (from its injection to MARGIN_S
# after its end), with the incident each joined; `opened` when it was that incident's first
# (an incident's ID is its first anomaly's).
SIGNALS_SQL = """
SELECT a.incident_id, a.anomaly_id = a.incident_id AS opened, i.opened_at,
       a.joined_at - f.started_at
FROM chaos.faults AS f
JOIN incidents.incident_anomalies AS a
  ON a.start_at <= COALESCE(f.ended_at, now()) + make_interval(secs => %(margin)s)
 AND a.end_at > f.started_at
JOIN incidents.incidents AS i ON i.incident_id = a.incident_id
WHERE f.id = %(fault)s
ORDER BY a.joined_at
"""

INCIDENT_SQL = """
SELECT severity, services, error_services FROM incidents.incidents
WHERE incident_id = %(id)s
"""

SENT_SQL = "SELECT count(*) FROM incidents.incident_events WHERE notification = 'sent'"
INCIDENTS_SQL = "SELECT count(*) FROM incidents.incidents"


def compose_command(
    args: list[str], env: dict[str, str], timeout_s: float
) -> subprocess.CompletedProcess[str]:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("no docker command on this machine")
    return subprocess.run(  # noqa: S603 (fixed arguments, no shell)
        [docker, "compose", *args],
        env=env,
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        check=False,
    )


def compose_variables() -> set[str]:
    """Every variable the Compose files read (${NAME}, ${NAME:-default})."""
    found: set[str] = set()
    for path in FILES:
        found |= set(re.findall(r"\$\{(\w+)", path.read_text(encoding="utf-8")))
    return found


def without_settings() -> dict[str, str]:
    """This environment without the stack's settings. Compose prefers the environment to
    --env-file, and task puts .env's settings into the environment: so every variable the
    Compose files read is taken out, and so is every COMPOSE_* (they steer Compose)."""
    read = compose_variables()
    return {
        name: value
        for name, value in os.environ.items()
        if name not in read and not name.startswith("COMPOSE_")
    }


def environment() -> dict[str, str]:
    """The environment `docker compose` runs in: no setting from .env, a new FAULT_TOKEN
    and the Docker socket's group."""
    env = without_settings()
    env["FAULT_TOKEN"] = secrets.token_urlsafe(32)
    env["DOCKER_SOCKET_GID"] = socket_group()
    return env


def socket_group() -> str:
    """The group of Docker's socket, which chaos-controller joins (docker-compose.yml): the
    docker group on Linux (CI), root's group in Docker Desktop's VM."""
    socket = Path("/var/run/docker.sock")
    if sys.platform == "linux" and socket.exists():
        return str(socket.stat().st_gid)
    return "0"


def env_file() -> dict[str, str]:
    """e2e.env's settings (NAME=value lines; # starts a comment line)."""
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    settings = (line.partition("=") for line in lines if line and not line.startswith("#"))
    return {name: value for name, _, value in settings}


def check_isolated(stack: Stack) -> None:
    """Before anything starts: the project is the test's own, nothing is published on a
    fixed port (the everyday stack's), the detector needs no MLflow, and nothing of .env
    got in. No value is ever shown: one of them could be the user's Discord webhook."""
    config = json.loads(stack.compose("config", "--format", "json"))
    services = config["services"]
    environments = {name: service.get("environment") or {} for name, service in services.items()}
    problems = []
    if config["name"] != PROJECT:
        problems.append(f"the project is {config['name']}, not {PROJECT}")
    fixed = sorted(
        name
        for name, service in services.items()
        for port in service.get("ports", [])
        if port.get("published")
    )
    if fixed:
        problems.append(f"published on fixed ports: {', '.join(fixed)}")
    if "mlflow" in services or "mlflow" in services["detector"].get("depends_on", {}):
        problems.append("the detector would wait for MLflow")
    if environments["detector"].get("MODELS_FROM") != "folders":
        problems.append("the detector would load MLflow's champion, not the repo's copy")
    if environments["correlator"].get("DISCORD_WEBHOOK_URL"):
        problems.append("a Discord webhook got in: DISCORD_WEBHOOK_URL must stay empty")
    if any(
        environments[name].get("FAULT_TOKEN") != stack.env["FAULT_TOKEN"]
        for name in ("chaos-controller", "shop-orders", "shop-payments", "shop-storefront")
    ):
        problems.append("a FAULT_TOKEN other than the test's own got in")
    for name in ("otel-collector", "chaos-controller"):
        if environments[name].get("COMPOSE_PROJECT") != PROJECT:
            problems.append(f"{name} would act on another project's containers")
    if environments["platform-db"].get("POSTGRES_PASSWORD") != env_file()["PLATFORM_DB_PASSWORD"]:
        problems.append("platform-db's password is not e2e.env's")
    if problems:
        pytest.fail("the end-to-end stack is not isolated: " + "; ".join(problems))


@pytest.fixture
def busy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment as `task` makes it from a filled-in .env, with made-up values."""
    for name, value in {
        "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/1/not-a-real-one",
        "FAULT_TOKEN": "the-users-own-fault-token",
        "PLATFORM_DB_PASSWORD": "the-users-own-password",
        "COMPOSE_PROJECT_NAME": "log-anomaly-platform",
        "COMPOSE_PROFILES": "ml",
        "TRAFFIC_START_HOUR": "3",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.usefixtures("docker", "busy_environment")
def test_the_end_to_end_project_takes_nothing_from_the_users_settings() -> None:
    stack = Stack(environment())
    check_isolated(stack)
    config = json.loads(stack.compose("config", "--format", "json"))
    assert config["services"]["shop-traffic"]["environment"]["TRAFFIC_START_HOUR"] == "18"


@pytest.mark.usefixtures("docker")
def test_the_everyday_project_keeps_its_own_containers() -> None:
    """Without the test's override, the Collector and chaos-controller act on the everyday
    project, as before. (e2e.env stands in for .env, so no user setting is read.)"""
    options = ["--env-file", str(ENV_FILE), "--profile", "*"]
    result = compose_command([*options, "config", "--format", "json"], without_settings(), 120)
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    for name in ("otel-collector", "chaos-controller"):
        assert services[name]["environment"]["COMPOSE_PROJECT"] == "log-anomaly-platform"


@pytest.fixture(scope="module")
def stack(docker: None) -> Iterator[Stack]:
    """The stack, built and started, then removed with its volumes."""
    stack = Stack(environment())
    check_isolated(stack)
    stack.down()  # whatever an interrupted run left behind
    try:
        stack.compose(
            "up", "--detach", "--build", "--wait", "--wait-timeout", "600", *SERVICES,
            timeout_s=1800,
        )  # fmt: skip
        host, _, port = stack.compose("port", "platform-db", "5432").strip().rpartition(":")
        password = env_file()["PLATFORM_DB_PASSWORD"]
        stack.database_url = f"postgresql://platform:{password}@{host}:{port}/platform"
        yield stack
    finally:
        stack.down()


def wait_for[T](stack: Stack, what: str, check: Callable[[], T | None], timeout_s: float) -> T:
    deadline = time.monotonic() + timeout_s
    while True:
        found = check()
        if found is not None:
            return found
        if time.monotonic() > deadline:
            pytest.fail(f"no {what} within {timeout_s:.0f} s\n\n{stack.diagnosis()}")
        time.sleep(POLL_S)


@pytest.mark.e2e
def test_a_database_outage_opens_an_incident(stack: Stack) -> None:
    def ready() -> bool | None:
        ((done,),) = stack.query(READY_SQL, scored=SCORED_FIRST)
        return True if done else None

    waited = time.monotonic()
    wait_for(stack, "scored minutes with no incident open", ready, 15 * 60)
    ((before,),) = stack.query(INCIDENTS_SQL)
    print(
        f"quiet after {time.monotonic() - waited:.0f} s;"
        f" the start opened {before} incident(s), all resolved"
    )

    # As `task chaos -- db_outage` does, but from inside the container: its API is
    # published nowhere. The CLI there finds the controller and the token by itself.
    stack.compose(
        "exec", "-T", "chaos-controller",
        "chaos-controller", "inject", FAULT, "--duration", str(FAULT_S),
    )  # fmt: skip

    def injected() -> int | None:
        ((fault, status, started_at),) = stack.query(FAULT_SQL)
        assert status not in ("failed", "aborted"), f"fault {fault} {status}"
        return int(fault) if started_at is not None else None

    fault = wait_for(stack, "injected fault", injected, 60)

    def opened() -> tuple[str, timedelta] | None:
        signals = stack.query(SIGNALS_SQL, fault=fault, margin=MARGIN_S)
        firsts = [(incident, after) for incident, first, _, after in signals if first]
        if firsts:
            return firsts[0]
        if signals:  # the fault's anomalies joined an incident opened before it
            incident, _, opened_at, _ = signals[0]
            pytest.fail(
                f"fault {fault}'s anomalies joined incident {incident}, opened at"
                f" {opened_at:%H:%M:%S} before the fault: a false alarm in the quiet"
                f" minutes\n\n{stack.diagnosis()}"
            )
        return None

    incident, detected_after = wait_for(
        stack, f"incident opened by fault {fault}", opened, FAULT_S + MARGIN_S + 60
    )
    print(f"fault {fault} ({FAULT}) opened incident {incident} after {detected_after}")

    # A database outage: shop-orders' own lines are errors, so the incident is at least
    # major (ADR 0041). Its later anomalies may still be joining: wait for them.
    def errors() -> tuple[str, list[str]] | None:
        ((severity, services, error_services),) = stack.query(INCIDENT_SQL, id=incident)
        return (severity, services) if "shop-orders" in error_services else None

    severity, services = wait_for(
        stack, f"error lines of shop-orders in incident {incident}", errors, FAULT_S + 180
    )
    assert severity in ("major", "critical")
    assert "shop-orders" in services
    # No webhook: the correlator only logged it.
    assert stack.query(SENT_SQL) == [(0,)]
