"""The whole stack as a Compose project of a test's own (ADR 0045, 0074): the end-to-end
tests' (test_e2e.py) and the load tests' (test_perf.py).

A test's project has its own name, containers, network and volumes, and reads its own
env file instead of .env. Compose prefers the environment to --env-file, and task puts
.env's settings into the environment: so `environment()` takes out every variable the
Compose files read, then adds a new FAULT_TOKEN, admin password and JWT secret, which
only the test knows and which go with the stack. None of them is ever shown.

Imported by name from the tests (the root pyproject adds this folder to pytest's path).
"""

import os
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, LiteralString

import psycopg
import pytest

from deploy_testing import ROOT

COMPOSE_FILE = ROOT / "docker-compose.yml"
# The test projects' changes: no fixed ports, platform-db on a free one, the detector on
# the deployed models' copy without MLflow (deploy/e2e/compose.yml), and settings without
# secrets of the user's (deploy/e2e/e2e.env).
TEST_FILE = ROOT / "deploy" / "e2e" / "compose.yml"
TEST_ENV_FILE = ROOT / "deploy" / "e2e" / "e2e.env"
ADMIN = "admin"  # the dashboard's admin account, which api-migrate creates

COUNTS_SQL = """
SELECT (SELECT count(*) FROM log_events),
       (SELECT count(DISTINCT start_at) FROM detector.window_scores),
       (SELECT count(*) FROM detector.anomalies),
       (SELECT count(*) FROM incidents.incidents),
       (SELECT count(*) FROM incidents.incidents WHERE status = 'open')
"""


@dataclass(frozen=True)
class Project:
    """A test's Compose project: its name, files, profiles and env file."""

    name: str
    files: tuple[Path, ...]
    profiles: tuple[str, ...]
    env_file: Path = TEST_ENV_FILE
    # The services whose last lines a failure's message shows.
    judges: tuple[str, ...] = ("log-ingestor", "detector", "correlator")

    def options(self) -> list[str]:
        options = ["--project-name", self.name, "--env-file", str(self.env_file)]
        for path in self.files:
            options += ["--file", str(path)]
        for profile in self.profiles:
            options += ["--profile", profile]
        return options

    def settings(self) -> dict[str, str]:
        """The env file's settings (NAME=value lines; # starts a comment line)."""
        return env_file(self.env_file)


@dataclass
class Stack:
    """A test's project, driven through `docker compose`."""

    project: Project
    env: dict[str, str]
    database_url: str = ""

    def run(self, *args: str, timeout_s: float = 300) -> subprocess.CompletedProcess[str]:
        return compose_command([*self.project.options(), *args], self.env, timeout_s)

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

    def address(self, service: str, port: int) -> tuple[str, int]:
        """Where this machine reaches a service's port, which Docker picked."""
        host, _, published = self.compose("port", service, str(port)).strip().rpartition(":")
        return host, int(published)

    def connect_platform_db(self) -> None:
        host, port = self.address("platform-db", 5432)
        password = self.project.settings()["PLATFORM_DB_PASSWORD"]
        self.database_url = f"postgresql://platform:{password}@{host}:{port}/platform"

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
        parts.append(self.run("logs", "--no-color", "--tail", "25", *self.project.judges).stdout)
        return "\n".join(parts)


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


def compose_variables(files: tuple[Path, ...]) -> set[str]:
    """Every variable the Compose files read (${NAME}, ${NAME:-default})."""
    found: set[str] = set()
    for path in files:
        found |= set(re.findall(r"\$\{(\w+)", path.read_text(encoding="utf-8")))
    return found


def without_settings(files: tuple[Path, ...]) -> dict[str, str]:
    """This environment without the stack's settings: every variable the Compose files
    read is taken out, and so is every COMPOSE_* (they steer Compose)."""
    read = compose_variables(files)
    return {
        name: value
        for name, value in os.environ.items()
        if name not in read and not name.startswith("COMPOSE_")
    }


def environment(project: Project) -> dict[str, str]:
    """The environment `docker compose` runs in: no setting from .env; a new FAULT_TOKEN,
    admin password and JWT secret; and the Docker socket's group."""
    env = without_settings(project.files)
    env["FAULT_TOKEN"] = secrets.token_urlsafe(32)
    env["API_ADMIN_USERNAME"] = ADMIN
    env["API_ADMIN_PASSWORD"] = secrets.token_urlsafe(24)  # 32 characters (at least 12)
    env["JWT_SECRET"] = secrets.token_urlsafe(48)  # 64 characters (at least 32)
    env["DOCKER_SOCKET_GID"] = socket_group()
    return env


def socket_group() -> str:
    """The group of Docker's socket, which chaos-controller joins (docker-compose.yml): the
    docker group on Linux (CI), root's group in Docker Desktop's VM."""
    socket = Path("/var/run/docker.sock")
    if sys.platform == "linux" and socket.exists():
        return str(socket.stat().st_gid)
    return "0"


def env_file(path: Path) -> dict[str, str]:
    """An env file's settings (NAME=value lines; # starts a comment line)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    settings = (line.partition("=") for line in lines if line and not line.startswith("#"))
    return {name: value for name, _, value in settings}


def fixed_ports(services: dict[str, Any]) -> list[str]:
    """The services Compose would publish on a fixed port of this machine."""
    return sorted(
        name
        for name, service in services.items()
        for port in service.get("ports", [])
        if port.get("published")
    )
