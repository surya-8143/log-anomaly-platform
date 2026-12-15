"""Fixtures for the log-ingestor tests. The helpers themselves are in ingestor_testing.py."""

from collections.abc import Iterator

import pytest

from ingestor_testing import Database, database_container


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
