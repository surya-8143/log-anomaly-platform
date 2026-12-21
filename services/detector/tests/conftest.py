"""Fixtures shared by the detector's tests. The helpers are in detector_testing.py."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from detector.cli import migrate
from detector_testing import Trained, train
from ingestor_testing import Database, Kafka, Redpanda, database_container


@pytest.fixture(scope="session")
def trained(tmp_path_factory: pytest.TempPathFactory) -> Trained:
    """Real model folders, trained by logad (it needs the ml[train] extra: PyTorch, onnx)."""
    pytest.importorskip("torch")
    pytest.importorskip("onnx")
    return train(tmp_path_factory.mktemp("models"))


@pytest.fixture(scope="session")
def database_once(docker: None) -> Iterator[Database]:
    """platform-db's Postgres with log-ingestor's tables and the detector schema, started
    once for the whole test run (a few seconds)."""
    with database_container() as database:
        migrate(database.url)
        yield database


@pytest.fixture
def database(database_once: Database) -> Iterator[Database]:
    """The database, empty again after each test."""
    yield database_once
    database_once.reset()
    database_once.execute("TRUNCATE detector.window_scores, detector.anomalies")


@pytest.fixture(scope="session")
def kafka(docker: None) -> Iterator[Kafka]:
    """Redpanda, started once for the whole test run (a few seconds)."""
    with Redpanda() as redpanda:
        yield Kafka(redpanda.get_bootstrap_server())
