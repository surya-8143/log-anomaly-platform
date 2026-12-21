"""Fixtures shared by the correlator's tests. The helpers are in correlator_testing.py."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from correlator.cli import migrate
from ingestor_testing import Database, Kafka, Redpanda, database_container


@pytest.fixture(scope="session")
def database_once(docker: None) -> Iterator[Database]:
    """platform-db's Postgres with log-ingestor's tables and the incidents schema, started
    once for the whole test run (a few seconds)."""
    with database_container() as database:
        migrate(database.url)
        yield database


@pytest.fixture
def database(database_once: Database) -> Iterator[Database]:
    """The database, empty again after each test."""
    yield database_once
    database_once.execute("TRUNCATE incidents.incidents RESTART IDENTITY CASCADE")


@pytest.fixture(scope="session")
def kafka(docker: None) -> Iterator[Kafka]:
    """Redpanda, started once for the whole test run (a few seconds)."""
    with Redpanda() as redpanda:
        yield Kafka(redpanda.get_bootstrap_server())
