"""The Docker backend against real containers: small ones labelled like Compose's, under a
project name of the test's own, plus one of "another project" and one of a service that is
not the shop's, which the backend must never touch. Made once for this file (each test
leaves them running), removed at the end."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import docker
import pytest

from chaos_controller.backend import DockerBackend, NotAllowedError
from chaos_controller.targets import TargetError
from chaos_testing import compose_image


@dataclass(frozen=True)
class Machine:
    """The test's containers: `ours` belong to the project the backend acts on."""

    client: Any
    project: str
    ours: list[Any]
    other_project: Any
    other_service: Any

    def started_at(self, container: Any) -> str:
        container.reload()
        return str(container.attrs["State"]["StartedAt"])

    def status(self, container: Any) -> str:
        container.reload()
        return str(container.status)


@pytest.fixture(scope="module")
def machine(docker: None) -> Iterator[Machine]:
    client = docker_client()
    project = f"lap-chaos-test-{uuid.uuid4().hex[:8]}"
    made: list[Any] = []

    def run(project: str, service: str) -> Any:
        container = client.containers.run(
            compose_image("toxiproxy"),  # small, and already on the machine
            detach=True,
            labels={
                "com.docker.compose.project": project,
                "com.docker.compose.service": service,
            },
        )
        made.append(container)
        return container

    try:
        yield Machine(
            client=client,
            project=project,
            ours=[run(project, "shop-payments"), run(project, "shop-payments")],
            other_project=run(f"{project}-other", "shop-payments"),
            other_service=run(project, "orders-db"),
        )
    finally:
        for container in made:
            container.remove(force=True)
        client.close()


def docker_client() -> Any:
    return docker.from_env()


def test_a_crash_kills_and_starts_every_instance_of_the_service(machine: Machine) -> None:
    before = {container.id: machine.started_at(container) for container in machine.ours}

    DockerBackend(machine.project).crash("shop-payments")

    for container in machine.ours:
        assert machine.status(container) == "running"
        assert machine.started_at(container) != before[container.id]


def test_another_projects_containers_are_never_touched(machine: Machine) -> None:
    others = [machine.other_project, machine.other_service]
    before = [machine.started_at(container) for container in others]

    DockerBackend(machine.project).crash("shop-payments")

    assert [machine.started_at(container) for container in others] == before


@pytest.mark.parametrize("service", ["orders-db", "platform-db", "redpanda", "chaos-controller"])
def test_only_shop_services_may_be_crashed(machine: Machine, service: str) -> None:
    before = machine.started_at(machine.other_service)

    with pytest.raises(NotAllowedError, match="not a shop service"):
        DockerBackend(machine.project).crash(service)

    assert machine.started_at(machine.other_service) == before


def test_healing_starts_a_stopped_instance(machine: Machine) -> None:
    stopped = machine.ours[0]
    stopped.kill()

    DockerBackend(machine.project).ensure_running("shop-payments")

    assert machine.status(stopped) == "running"


def test_a_crash_of_a_service_with_no_container_is_an_error(machine: Machine) -> None:
    with pytest.raises(TargetError, match="shop-orders: no container"):
        DockerBackend(machine.project).crash("shop-orders")


def test_a_label_filter_docker_ignored_would_not_widen_the_choice(machine: Machine) -> None:
    class IgnoresFilters:
        """A client whose list() returns every test container, whatever the filters."""

        def __init__(self) -> None:
            self.containers = self

        def list(self, **_: Any) -> list[Any]:
            return [*machine.ours, machine.other_project, machine.other_service]

    before = machine.started_at(machine.other_project)

    DockerBackend(machine.project, client=IgnoresFilters()).crash("shop-payments")

    assert machine.started_at(machine.other_project) == before
