"""Fixtures shared by the detector's tests. The helpers are in detector_testing.py."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator

import pytest
from docker.errors import ImageNotFound
from testcontainers.core.container import DockerContainer
from testcontainers.core.docker_client import DockerClient
from testcontainers.core.wait_strategies import ExecWaitStrategy

from detector.champion import TRACES, WINDOWS
from detector.cli import migrate
from detector_testing import Trained, train
from ingestor_testing import Database, Kafka, Redpanda, compose_image, database_container

MLFLOW_IMAGE = compose_image("mlflow")
HEALTHY = "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/health', timeout=3)"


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
    database_once.execute(
        "TRUNCATE detector.window_scores, detector.anomalies, detector.model_events,"
        " detector.training_windows, detector.training_traces, detector.shadow_minutes"
    )


@pytest.fixture(scope="session")
def kafka(docker: None) -> Iterator[Kafka]:
    """Redpanda, started once for the whole test run (a few seconds)."""
    with Redpanda() as redpanda:
        yield Kafka(redpanda.get_bootstrap_server())


@pytest.fixture(scope="session")
def mlflow_once(docker: None) -> Iterator[str]:
    """MLflow's tracking server from the stack's image, with SQLite in place of
    mlflow-db, started once for the whole test run (about 15 s): its URL. The image is
    built by Compose, not pulled: without it, skipped on the laptop and failed in CI."""
    try:
        DockerClient().client.images.get(MLFLOW_IMAGE)
    except ImageNotFound:
        build = "docker compose --profile ml build mlflow"
        if os.environ.get("CI"):
            pytest.fail(f"{MLFLOW_IMAGE} is missing: {build}")
        pytest.skip(f"{MLFLOW_IMAGE} is not built: {build}")
    container = (
        DockerContainer(MLFLOW_IMAGE)
        .with_command(
            "mlflow server --host=0.0.0.0 --port=5000 --workers=1"
            " --backend-store-uri=sqlite:////home/mlflow/mlflow.db"
            " --artifacts-destination=/mlartifacts --serve-artifacts"
        )
        .with_env("MLFLOW_SERVER_ENABLE_JOB_EXECUTION", "false")
        .with_exposed_ports(5000)
        .waiting_for(ExecWaitStrategy(["python", "-c", HEALTHY]))
    )
    with container:
        yield f"http://{container.get_container_host_ip()}:{container.get_exposed_port(5000)}"


@pytest.fixture
def mlflow_server(mlflow_once: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The real MLflow, with neither model registered when a test starts."""
    import mlflow
    from mlflow import MlflowClient
    from mlflow.exceptions import MlflowException

    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    yield mlflow_once
    client = MlflowClient(tracking_uri=mlflow_once, registry_uri=mlflow_once)
    for name in (TRACES, WINDOWS):
        with contextlib.suppress(MlflowException):  # not registered by this test
            client.delete_registered_model(name)
    # logad's register() sets MLflow's global URIs; None: back to the defaults.
    mlflow.set_tracking_uri(None)  # type: ignore[arg-type]
    mlflow.set_registry_uri(None)  # type: ignore[arg-type]
