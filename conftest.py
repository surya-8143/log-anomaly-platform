"""Shared by every Python test in the repo: pytest loads this file before the tests."""

import os

import pytest
from testcontainers.core.config import testcontainers_config
from testcontainers.core.docker_client import DockerClient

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
