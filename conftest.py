"""Shared by every Python test in the repo: pytest loads this file before the tests.

Hypothesis profiles, for the property tests (ml/, the contract tests):

- ``dev`` (default): new random examples each run, so local runs keep exploring.
- ``ci`` (``HYPOTHESIS_PROFILE=ci``, set in the CI workflow): more examples, and the
  same ones every run, so a required check never fails by chance.

No deadline in either: timings on a laptop or a shared CI runner vary too much.
"""

import os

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
