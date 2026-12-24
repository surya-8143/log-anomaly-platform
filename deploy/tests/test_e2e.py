"""The platform end to end (tasks 5.7, 8.1 and 9.2; ADR 0045, 0073, 0082): the whole stack in
Compose, and one database outage. Playwright (e2e/) starts it as a person would: it signs in
to the dashboard as the admin, starts the outage in the Chaos Lab, and watches it be detected
and its incident resolve. Then one test says whether the dashboard showed all that, and
another whether platform-db holds the incident as it should: when one fails, the other says
on which side to look.

The stack runs as its own Compose project, log-anomaly-e2e (deploy/e2e/compose.yml): its
own containers, network and volumes, nothing on a fixed port, so it can run next to the
everyday stack. Its detector runs the copy of the deployed models (ADR 0044), and it gets
none of .env's settings: no Discord webhook, and a new random FAULT_TOKEN, admin password
and JWT secret, which only the test knows and which go with the stack.

The end-to-end tests take about 12 minutes and the whole stack's memory, so pytest leaves
them out unless asked (`-m e2e`, the root pyproject's addopts): `task test:e2e` runs them,
and CI's e2e job. The check of the project's settings is quick and always runs.
"""

import json
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta

import pytest

from deploy_testing import ROOT
from stack_testing import (
    ADMIN,
    COMPOSE_FILE,
    TEST_FILE,
    Project,
    Stack,
    compose_command,
    environment,
    fixed_ports,
    without_settings,
)

PROJECT = "log-anomaly-e2e"
E2E = Project(
    PROJECT,
    files=(COMPOSE_FILE, TEST_FILE),
    profiles=("shop", "pipeline", "chaos", "detector", "api"),
    judges=("log-ingestor", "detector", "correlator", "chaos-controller"),
)
# What the test starts; Compose adds what they depend on (not Redpanda Console or MLflow).
SERVICES = (
    "shop-traffic",
    "otel-collector",
    "log-ingestor",
    "chaos-controller",
    "detector",
    "correlator",
    "platform-api",
    "dashboard",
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
# The browser's part (ADR 0073), run with the Playwright in the root's node_modules (npm ci).
PLAYWRIGHT_DIR = ROOT / "e2e"
PLAYWRIGHT = ROOT / "node_modules" / "@playwright" / "test" / "cli.js"
PLAYWRIGHT_TIMEOUT_S = 25 * 60  # its own limit is 20 minutes (e2e/playwright.config.ts)


READY_SQL = """
SELECT count(DISTINCT start_at) >= %(scored)s
       AND NOT EXISTS (SELECT 1 FROM incidents.incidents WHERE status = 'open')
FROM detector.window_scores
"""

# In a new stack, only what the browser started.
FAULTS_SQL = "SELECT id, status FROM chaos.faults ORDER BY id"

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

# Who started the faults, through the API (ADR 0054): its record of each start.
STARTED_SQL = """
SELECT u.username, s.role, s.scenario
FROM api.chaos_starts AS s JOIN api.users AS u USING (user_id)
ORDER BY s.start_id
"""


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
    if fixed := fixed_ports(services):
        problems.append(f"published on fixed ports: {', '.join(fixed)}")
    if "mlflow" in services or "mlflow" in services["detector"].get("depends_on", {}):
        problems.append("the detector would wait for MLflow")
    if environments["detector"].get("MODELS_FROM") != "folders":
        problems.append("the detector would load MLflow's champion, not the repo's copy")
    if environments["correlator"].get("DISCORD_WEBHOOK_URL"):
        problems.append("a Discord webhook got in: DISCORD_WEBHOOK_URL must stay empty")
    if any(
        environments[name].get("FAULT_TOKEN") != stack.env["FAULT_TOKEN"]
        for name in (
            "chaos-controller", "shop-orders", "shop-payments", "shop-storefront",
            "platform-api",
        )
    ):  # fmt: skip
        problems.append("a FAULT_TOKEN other than the test's own got in")
    if environments["platform-api"].get("JWT_SECRET") != stack.env["JWT_SECRET"]:
        problems.append("a JWT_SECRET other than the test's own got in")
    admin = environments["api-migrate"]
    if (admin.get("API_ADMIN_USERNAME"), admin.get("API_ADMIN_PASSWORD")) != (
        ADMIN,
        stack.env["API_ADMIN_PASSWORD"],
    ):
        problems.append("an admin account other than the test's own got in")
    for name in ("otel-collector", "chaos-controller"):
        if environments[name].get("COMPOSE_PROJECT") != PROJECT:
            problems.append(f"{name} would act on another project's containers")
    if (
        environments["platform-db"].get("POSTGRES_PASSWORD")
        != E2E.settings()["PLATFORM_DB_PASSWORD"]
    ):
        problems.append("platform-db's password is not e2e.env's")
    if problems:
        pytest.fail("the end-to-end stack is not isolated: " + "; ".join(problems))


@pytest.mark.usefixtures("docker", "busy_environment")
def test_the_end_to_end_project_takes_nothing_from_the_users_settings() -> None:
    stack = Stack(E2E, environment(E2E))
    check_isolated(stack)
    config = json.loads(stack.compose("config", "--format", "json"))
    assert config["services"]["shop-traffic"]["environment"]["TRAFFIC_START_HOUR"] == "18"


@pytest.mark.usefixtures("docker")
def test_the_everyday_project_keeps_its_own_containers() -> None:
    """Without the test's override, the Collector and chaos-controller act on the everyday
    project, as before. (e2e.env stands in for .env, so no user setting is read.)"""
    options = ["--env-file", str(E2E.env_file), "--profile", "*"]
    env = without_settings(E2E.files)
    result = compose_command([*options, "config", "--format", "json"], env, 120)
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    for name in ("otel-collector", "chaos-controller"):
        assert services[name]["environment"]["COMPOSE_PROJECT"] == "log-anomaly-platform"


@pytest.fixture(scope="module")
def stack(docker: None) -> Iterator[Stack]:
    """The stack, built and started, then removed with its volumes."""
    stack = Stack(E2E, environment(E2E))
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


def wait_for[T](stack: Stack, what: str, check: Callable[[], T | None], timeout_s: float) -> T:
    deadline = time.monotonic() + timeout_s
    while True:
        found = check()
        if found is not None:
            return found
        if time.monotonic() > deadline:
            pytest.fail(f"no {what} within {timeout_s:.0f} s\n\n{stack.diagnosis()}")
        time.sleep(POLL_S)


def wait_for_quiet(stack: Stack) -> None:
    """Until the detector has scored SCORED_FIRST minutes and no incident is open: the
    stack's start has opened what it opens, and it has resolved."""

    def ready() -> bool | None:
        ((done,),) = stack.query(READY_SQL, scored=SCORED_FIRST)
        return True if done else None

    waited = time.monotonic()
    wait_for(stack, "scored minutes with no incident open", ready, 15 * 60)
    ((before,),) = stack.query(INCIDENTS_SQL)
    print(
        f"quiet after {time.monotonic() - waited:.0f} s; {before} incident(s) before, all resolved"
    )


@dataclass(frozen=True)
class ChaosRun:
    """What the browser did: Playwright's output, and the faults it left in platform-db."""

    exit_code: int
    output: str
    faults: list[tuple[int, str]]  # id, status


@pytest.fixture(scope="module")
def chaos_run(stack: Stack) -> ChaosRun:
    """The one outage of these tests, in a browser (e2e/tests/chaos-run.spec.ts, ADR 0073)
    through the dashboard's nginx and platform-api. A failure there is for the tests to
    tell: what the platform did with the fault is worth knowing all the more."""
    node = shutil.which("node")
    if node is None or not PLAYWRIGHT.exists():
        pytest.fail("no Playwright: install the JS packages first (npm ci, in the repo root)")
    wait_for_quiet(stack)
    host, port = stack.address("dashboard", 8080)
    env = without_settings(E2E.files) | {
        "DASHBOARD_URL": f"http://{host}:{port}",
        "E2E_ADMIN_USERNAME": ADMIN,
        "E2E_ADMIN_PASSWORD": stack.env["API_ADMIN_PASSWORD"],
    }
    result = subprocess.run(  # noqa: S603 (fixed arguments, no shell)
        [node, str(PLAYWRIGHT), "test"],
        env=env,
        cwd=PLAYWRIGHT_DIR,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=PLAYWRIGHT_TIMEOUT_S,
        check=False,
    )
    output = f"{result.stdout[-6000:]}{result.stderr[-2000:]}"
    return ChaosRun(result.returncode, output, stack.query(FAULTS_SQL))


@pytest.mark.e2e
def test_the_dashboard_follows_a_chaos_run(stack: Stack, chaos_run: ChaosRun) -> None:
    """Sign in as the admin by the form, start a database outage in the Chaos Lab, see it
    detected within 120 s and its incident resolved within 15 minutes."""
    print(chaos_run.output)
    if chaos_run.exit_code != 0:
        pytest.fail(
            f"Playwright failed ({chaos_run.exit_code}); its trace and screenshot are in"
            f" e2e/test-results, its report in e2e/playwright-report:\n"
            f"{chaos_run.output}\n\n{stack.diagnosis()}"
        )
    # The page's Start went through the API, as the admin who signed in: one fault.
    assert stack.query(STARTED_SQL) == [(ADMIN, "admin", FAULT)]


@pytest.mark.e2e
def test_its_outage_opened_an_incident(stack: Stack, chaos_run: ChaosRun) -> None:
    """The same fault, in platform-db: it opened an incident of its own, with shop-orders'
    error lines, and nobody was notified."""
    assert len(chaos_run.faults) == 1, f"the browser left {len(chaos_run.faults)} faults"
    [(fault, status)] = chaos_run.faults
    assert status not in ("failed", "aborted"), f"fault {fault} {status}"

    # Both are there by now if the browser saw the run to its end; if it stopped early,
    # the platform may still be at work.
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
    # major (ADR 0041).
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
