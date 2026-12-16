"""Fixtures for the chaos-controller tests. The helpers themselves are in chaos_testing.py."""

from collections.abc import Iterator

import pytest

from chaos_testing import Database, Recorder, database_container, toxiproxy_container


@pytest.fixture(scope="session")
def database_once(docker: None) -> Iterator[Database]:
    """Postgres, started once for the whole test run (a few seconds)."""
    with database_container() as database:
        yield database


@pytest.fixture
def database(database_once: Database) -> Iterator[Database]:
    """The database, empty again after each test."""
    yield database_once
    database_once.reset()


@pytest.fixture(scope="session")
def toxiproxy(docker: None) -> Iterator[str]:
    """Toxiproxy's API, started once for the whole test run."""
    with toxiproxy_container() as api:
        yield api


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()
