"""Fixtures for platform-api's tests: platform-db's Postgres with every other service's
tables, and the API's role and schema made by `platform-api migrate`."""

from collections.abc import Iterator

import pytest

from api_testing import ROLE, as_role
from chaos_controller.cli import migrate as migrate_chaos
from correlator.cli import migrate as migrate_correlator
from detector.cli import migrate as migrate_detector
from ingestor_testing import Database, database_container
from platform_api.cli import migrate


@pytest.fixture(scope="session")
def platform_db(docker: None) -> Iterator[Database]:
    """Postgres with log-ingestor's, the detector's, the correlator's and chaos-controller's
    tables, as platform-db's owner, started once for the whole test run."""
    with database_container() as database:
        migrate_detector(database.url)
        migrate_correlator(database.url)
        migrate_chaos(database.url)
        yield database


@pytest.fixture
def database(platform_db: Database) -> Iterator[Database]:
    """platform-db as its owner, with no API role or schema; both removed after the test."""
    yield platform_db
    platform_db.execute("DROP SCHEMA IF EXISTS api CASCADE")
    platform_db.execute(f"DROP ROLE IF EXISTS {ROLE}")


@pytest.fixture
def api(database: Database) -> Database:
    """Migrated: platform-db as the API's role sees it."""
    migrate(database.url, as_role(database.url))
    return Database(as_role(database.url))
