"""The backend: crashes that only the orchestrator can cause. In Compose that is the Docker
API, through Docker's socket; in Kubernetes the Kubernetes API (ADR 0092).

The Docker socket can do anything to every container on the machine, so the backend limits
itself: only containers of this Compose project (its `com.docker.compose.project` label), and
only the shop's services. Anything else is refused before Docker is asked.

Kubernetes sets the limit itself: the controller's account may list and delete pods in the
shop's namespace, and nothing else. That the shop's database, which is there too, is left alone
is still up to this backend.
"""

import ssl
from pathlib import Path
from typing import Any, Protocol

import docker
import httpx
from docker.errors import DockerException

from chaos_controller.targets import TIMEOUT_S, TargetError

# The services a crash may hit. Never a database, Redpanda or the platform itself.
SHOP_SERVICES = frozenset({"shop-storefront", "shop-orders", "shop-payments"})

# Where a pod finds what it needs to talk to Kubernetes: `token` and `ca.crt`.
LOGIN = Path("/var/run/secrets/kubernetes.io/serviceaccount")


class NotAllowedError(TargetError):
    """A service outside SHOP_SERVICES."""


def check_allowed(service: str) -> None:
    if service not in SHOP_SERVICES:
        raise NotAllowedError(f"{service}: not a shop service; the controller leaves it alone")


class Backend(Protocol):
    """What the scenarios ask of the orchestrator. Synchronous: run it in a thread."""

    def crash(self, service: str) -> None:
        """Kills every instance of the service at once (no graceful stop) and starts it
        again, as Kubernetes makes a new pod for a deleted one."""

    def ensure_running(self, service: str) -> None:
        """Starts any instance of the service that is not running (healing)."""

    def close(self) -> None:
        """At shutdown."""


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
        check_allowed(service)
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


class KubernetesBackend:
    """The backend in Kubernetes. `login` is a folder with the account's `token` and the
    `ca.crt` that Kubernetes proves itself with (tests pass their own)."""

    def __init__(
        self,
        url: str,
        namespace: str,
        login: Path = LOGIN,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.namespace = namespace
        self._token = login / "token"
        self._http = httpx.Client(
            base_url=f"{url}/api/v1/namespaces/{namespace}",
            timeout=TIMEOUT_S,
            verify=ssl.create_default_context(cafile=login / "ca.crt"),
            transport=transport,
        )

    def crash(self, service: str) -> None:
        pods = self._pods(service)
        if not pods:
            raise TargetError(f"{service}: no pod in namespace {self.namespace}")
        for pod in pods:
            # At once, not after the seconds in which a pod that is told to stop still answers.
            # Its Deployment makes a new one.
            self._call("DELETE", f"/pods/{pod}", {"gracePeriodSeconds": 0}, missing_ok=True)

    def ensure_running(self, service: str) -> None:
        """Nothing to do: Kubernetes starts a container that stopped, and replaces a pod that
        is gone."""
        check_allowed(service)

    def close(self) -> None:
        self._http.close()

    def _pods(self, service: str) -> list[str]:
        check_allowed(service)
        label = "app.kubernetes.io/name"
        found = self._call("GET", "/pods", {"labelSelector": f"{label}={service}"}).json()
        # Checked again here, as for Docker.
        return [
            pod["metadata"]["name"]
            for pod in found["items"]
            if pod["metadata"].get("labels", {}).get(label) == service
        ]

    def _call(
        self, method: str, path: str, params: dict[str, Any], missing_ok: bool = False
    ) -> httpx.Response:
        try:
            # Read each time: Kubernetes replaces it about once an hour.
            token = self._token.read_text(encoding="ascii").strip()
            response = self._http.request(
                method, path, params=params, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError as exc:
            raise TargetError(f"kubernetes: {exc!r}") from exc
        except OSError as exc:  # no token; its text names the file
            raise TargetError(f"kubernetes: {exc}") from exc
        if response.is_success or (missing_ok and response.status_code == 404):
            return response
        raise TargetError(f"kubernetes: {method} {path}: {response.status_code} {response.text}")
