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


# ---- TEMPORARY DIAGNOSTIC (not to be merged): times full garbage collections in CI.
import gc as _gc  # noqa: E402
import time as _time  # noqa: E402

_gc_test = {"id": "(collection)"}
_gc_start: list[float] = []
_gc_pauses: list[tuple[float, str]] = []


def _gc_callback(phase: str, info: dict[str, int]) -> None:
    if info.get("generation") != 2:
        return
    if phase == "start":
        _gc_start.append(_time.perf_counter())
    elif _gc_start:
        _gc_pauses.append((_time.perf_counter() - _gc_start.pop(), _gc_test["id"]))


_gc.callbacks.append(_gc_callback)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    _gc_test["id"] = item.nodeid


def pytest_terminal_summary(terminalreporter: object) -> None:
    print(f"\nGCWATCH full collections: {len(_gc_pauses)}")
    for seconds, test in _gc_pauses:
        if seconds >= 0.05:
            print(f"GCWATCH {seconds * 1000:7.1f} ms {test}")
