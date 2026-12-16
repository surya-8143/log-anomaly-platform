"""The backend: crashes that only the orchestrator can cause. In Compose that is the Docker
API, through Docker's socket; in Kubernetes (Phase 10) the Kubernetes API, allowed only to
delete pods in the shop's namespace.

The Docker socket can do anything to every container on the machine, so this backend
limits itself: only containers of this Compose project (its `com.docker.compose.project`
label), and only the shop's services. Anything else is refused before Docker is asked.
"""

from typing import Any, Protocol

import docker
from docker.errors import DockerException

from chaos_controller.targets import TargetError

# The services a crash may hit. Never a database, Redpanda or the platform itself.
SHOP_SERVICES = frozenset({"shop-storefront", "shop-orders", "shop-payments"})


class NotAllowedError(TargetError):
    """A service outside SHOP_SERVICES."""


class Backend(Protocol):
    """What the scenarios ask of the orchestrator. Synchronous: run it in a thread."""

    def crash(self, service: str) -> None:
        """Kills every instance of the service at once (no graceful stop) and starts it
        again, as Kubernetes makes a new pod for a deleted one."""

    def ensure_running(self, service: str) -> None:
        """Starts any instance of the service that is not running (healing)."""


class DockerBackend:
    """The backend in Compose. `client` is a docker.DockerClient (tests pass their own)."""

    def __init__(self, project: str, client: Any = None) -> None:
        self.project = project
        self._client = client

    def crash(self, service: str) -> None:
        containers = self._containers(service)
        if not containers:
            raise TargetError(f"{service}: no container in Compose project {self.project}")
        try:
            for container in containers:
                # A container killed through the API counts as stopped by hand: its
                # restart policy does not start it again, so the controller does.
                container.kill()
                container.start()
        except DockerException as exc:
            raise TargetError(f"{service}: {exc}") from exc

    def ensure_running(self, service: str) -> None:
        try:
            for container in self._containers(service):
                if container.status != "running":
                    container.start()
        except DockerException as exc:
            raise TargetError(f"{service}: {exc}") from exc

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def _containers(self, service: str) -> list[Any]:
        if service not in SHOP_SERVICES:
            raise NotAllowedError(f"{service}: not a shop service; the controller leaves it alone")
        labels = [
            f"com.docker.compose.project={self.project}",
            f"com.docker.compose.service={service}",
        ]
        try:
            if self._client is None:
                self._client = docker.from_env()
            containers: list[Any] = self._client.containers.list(
                all=True, filters={"label": labels}
            )
        except DockerException as exc:
            raise TargetError(f"docker: {exc}") from exc
        # Checked again here, so a filter Docker ignored could not widen the choice.
        return [
            container
            for container in containers
            if container.labels.get("com.docker.compose.project") == self.project
            and container.labels.get("com.docker.compose.service") == service
        ]
