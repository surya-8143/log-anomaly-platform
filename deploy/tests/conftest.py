"""Fixtures for the deploy/ tests. The helpers themselves are in deploy_testing.py."""

from collections.abc import Iterator

import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import ExecWaitStrategy

from deploy_testing import ROOT, compose_image


@pytest.fixture(scope="session")
def network(docker: None) -> Iterator[Network]:
    """A Docker network for the test containers, as Compose gives the stack one."""
    with Network() as network:
        yield network


@pytest.fixture(scope="session")
def redpanda(network: Network) -> Iterator[DockerContainer]:
    """One broker for the whole run (about 5 s to start), named `redpanda` on the network as
    in Compose. Its topics are whatever the tests made: run the init script first."""
    container = (
        DockerContainer(compose_image("redpanda"))
        .with_command(
            "redpanda start --mode=dev-container --smp=1 --memory=512M"
            " --kafka-addr=0.0.0.0:9092 --advertise-kafka-addr=redpanda:9092"
        )
        .with_network(network)
        .with_network_aliases("redpanda")
        .with_volume_mapping(ROOT / "deploy" / "redpanda", "/scripts")
        .waiting_for(
            ExecWaitStrategy(["sh", "-c", "rpk cluster health | grep -Eq 'Healthy:.+true'"])
        )
    )
    with container:
        yield container


@pytest.fixture
def busy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment as `task` makes it from a filled-in .env, with made-up values."""
    for name, value in {
        "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/1/not-a-real-one",
        "FAULT_TOKEN": "the-users-own-fault-token",
        "PLATFORM_DB_PASSWORD": "the-users-own-password",
        "API_ADMIN_USERNAME": "the-users-own-admin",
        "API_ADMIN_PASSWORD": "the-users-own-admin-password",
        "JWT_SECRET": "the-users-own-jwt-secret",
        "COMPOSE_PROJECT_NAME": "log-anomaly-platform",
        "COMPOSE_PROFILES": "ml",
        "TRAFFIC_START_HOUR": "3",
    }.items():
        monkeypatch.setenv(name, value)
