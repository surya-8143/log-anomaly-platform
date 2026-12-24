"""Shared by every Python test in the repo: pytest loads this file before the tests.

Hypothesis profiles, for the property tests (ml/, the contract tests):

- ``dev`` (default): new random examples each run, so local runs keep exploring.
- ``ci`` (``HYPOTHESIS_PROFILE=ci``, set in the CI workflow): more examples, and the
  same ones every run, so a required check never fails by chance.

No deadline in either: timings on a laptop or a shared CI runner vary too much.

And each test's layer (docs/testing.md, ADR 0080), a marker to choose tests by: the one it
is marked with (contract, e2e, perf), else integration if it needs Docker, else unit.

And no test sees the settings of the user's own stack (.env): see STACK below.
"""

import os
import re
from pathlib import Path

import pytest
from hypothesis import settings
from testcontainers.core.config import testcontainers_config
from testcontainers.core.docker_client import DockerClient

settings.register_profile("dev", max_examples=100, deadline=None)
settings.register_profile("ci", max_examples=300, deadline=None, derandomize=True)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))

# The container that removes test containers even when pytest is killed. The version
# already on the laptop; testcontainers' default (0.8.1) would be another download.
testcontainers_config.ryuk_image = "testcontainers/ryuk:0.14.0"

# `task` puts .env into the environment, and the services read their settings there: a test
# that names no webhook would post to the user's Discord channel, one that names no MLflow
# would log to theirs. So the stack's settings are taken out before any test is loaded:
# every variable the Compose file reads, and MLflow's address. The tools' own settings
# (cache folders, telemetry off) stay.
COMPOSE = Path(__file__).with_name("docker-compose.yml").read_text(encoding="utf-8")
STACK = {*re.findall(r"\$\{(\w+)", COMPOSE), "MLFLOW_TRACKING_URI"}
for name in STACK:
    os.environ.pop(name, None)

# Some tests load ONNX Runtime before the package that turns its telemetry off (ADR 0006).
os.environ["ORT_DISABLE_TELEMETRY"] = "1"


MARKED = ("contract", "e2e", "perf")


@pytest.hookimpl(tryfirst=True)  # before pytest's own, which picks the tests -m asks for
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if any(item.get_closest_marker(name) for name in MARKED):
            continue
        # Every fixture it takes, those its fixtures take too.
        needs_docker = "docker" in getattr(item, "fixturenames", ())
        item.add_marker(pytest.mark.integration if needs_docker else pytest.mark.unit)


@pytest.fixture(scope="session")
def docker() -> None:
    """For tests with Testcontainers: skipped without Docker on the laptop, failed in CI,
    where they must run."""
    try:
        DockerClient().client.ping()
    except Exception as exc:
        if os.environ.get("CI"):
            pytest.fail(f"these tests need Docker: {exc}")
        pytest.skip("Docker is not running: start Docker Desktop to run these tests")
