"""Fixtures for the shop-orders tests. The helpers themselves are in orders_testing.py."""

from collections.abc import Iterator

import pytest

from orders_testing import Database, database_containers


@pytest.fixture(scope="session")
def database_once(docker: None) -> Iterator[Database]:
    """Postgres and Toxiproxy, started once for the whole test run (a few seconds)."""
    with database_containers() as database:
        yield database


@pytest.fixture
def database(database_once: Database) -> Iterator[Database]:
    """The database, healthy and empty again after each test."""
    yield database_once
    database_once.toxiproxy.reset()
    database_once.clear()
