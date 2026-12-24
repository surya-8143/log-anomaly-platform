"""The Kubernetes backend. First against a real Kubernetes API, as the account that it has in
the cluster and with the rights that the shop's chart gives that account: k3s without the part
that runs pods, so they are made, listed and deleted but never start. Then against answers that
the real one gives too rarely to wait for."""

import json
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import certifi
import httpx
import pytest
from pydantic import SecretStr
from testcontainers.core.container import DockerContainer

from chaos_controller.app import real_targets
from chaos_controller.backend import KubernetesBackend, NotAllowedError
from chaos_controller.config import Settings
from chaos_controller.targets import TargetError
from chaos_testing import ROOT, TOKEN, wait_until

K3S = "rancher/k3s:v1.35.5-k3s1"
RIGHTS = ROOT / "deploy/helm/shop/templates/chaos-controller.yaml"
ACCOUNT = "system:serviceaccount:platform:chaos-controller"


# ---------------------------------------------------------------- a real one
@dataclass(frozen=True)
class Cluster:
    container: DockerContainer
    url: str
    login: Path  # as in the controller's pod

    def kubectl(self, command: str, stdin: str = "") -> str:
        """As the cluster's administrator."""
        script = f"kubectl {command} <<'END'\n{stdin}\nEND" if stdin else f"kubectl {command}"
        done = self.container.exec(["sh", "-c", script])
        output: str = done.output.decode()
        assert done.exit_code == 0, output
        return output

    def pods(self) -> dict[str, set[str]]:
        """The IDs of the pods, by `namespace/service`."""
        found: dict[str, set[str]] = {}
        for pod in json.loads(self.kubectl("get pods --all-namespaces -o json"))["items"]:
            told = pod["metadata"]
            service = f"{told['namespace']}/{told['labels']['app.kubernetes.io/name']}"
            found.setdefault(service, set()).add(told["uid"])
        return found


def deployment(namespace: str, service: str, pods: int) -> dict[str, Any]:
    labels = {"app.kubernetes.io/name": service}
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": service, "namespace": namespace},
        "spec": {
            "replicas": pods,
            "selector": {"matchLabels": labels},
            "template": {
                "metadata": {"labels": labels},
                "spec": {"containers": [{"name": "it", "image": "never-started"}]},
            },
        },
    }


DEPLOYED = {"shop/shop-payments": 2, "shop/orders-db": 1, "other/shop-payments": 1}


@pytest.fixture(scope="module")
def cluster(docker: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cluster]:
    container = (
        DockerContainer(K3S)
        .with_command(
            "server --disable-agent --tls-san=127.0.0.1"
            " --disable=traefik,metrics-server,servicelb,local-storage,coredns"
        )
        .with_exposed_ports(6443)
        .with_tmpfs_mount("/run")
        .with_tmpfs_mount("/var/run")
    )
    with container:
        wait_until(
            lambda: container.exec(["kubectl", "get", "--raw", "/readyz"]).exit_code == 0, 90
        )
        login = tmp_path_factory.mktemp("login")
        made = Cluster(container, f"https://127.0.0.1:{container.get_exposed_port(6443)}", login)
        for namespace in ("shop", "platform", "other"):
            made.kubectl(f"create namespace {namespace}")
        rights = RIGHTS.read_text(encoding="utf-8").replace("{{ .Release.Namespace }}", "shop")
        assert "{{" not in rights
        made.kubectl("apply -f -", rights)
        made.kubectl("--namespace platform create serviceaccount chaos-controller")
        for name, pods in DEPLOYED.items():
            namespace, service = name.split("/")
            made.kubectl("apply -f -", json.dumps(deployment(namespace, service, pods)))
        wait_until(lambda: {name: len(ids) for name, ids in made.pods().items()} == DEPLOYED, 60)

        token = made.kubectl("--namespace platform create token chaos-controller")
        (login / "token").write_text(token, encoding="ascii")
        ca = container.exec(["cat", "/var/lib/rancher/k3s/server/tls/server-ca.crt"]).output
        (login / "ca.crt").write_bytes(ca)
        yield made


@pytest.fixture
def backend(cluster: Cluster) -> Iterator[KubernetesBackend]:
    made = KubernetesBackend(cluster.url, "shop", cluster.login)
    yield made
    made.close()


def test_a_crash_deletes_every_pod_of_the_service_and_no_other(
    cluster: Cluster, backend: KubernetesBackend
) -> None:
    before = cluster.pods()

    backend.crash("shop-payments")

    # At once: a pod that is only told to stop would still be there.
    assert not before["shop/shop-payments"] & cluster.pods().get("shop/shop-payments", set())
    # Kubernetes makes new ones, by itself.
    wait_until(lambda: len(cluster.pods().get("shop/shop-payments", ())) == 2)
    after = cluster.pods()
    for other in ("shop/orders-db", "other/shop-payments"):
        assert after[other] == before[other]


@pytest.mark.parametrize("service", ["orders-db", "toxiproxy", "redpanda", "chaos-controller"])
def test_only_shop_services_may_be_crashed(
    cluster: Cluster, backend: KubernetesBackend, service: str
) -> None:
    before = cluster.pods()

    for act in (backend.crash, backend.ensure_running):
        with pytest.raises(NotAllowedError, match="not a shop service"):
            act(service)

    assert cluster.pods() == before


def test_a_crash_of_a_service_with_no_pod_is_an_error(backend: KubernetesBackend) -> None:
    with pytest.raises(TargetError, match="shop-orders: no pod in namespace shop"):
        backend.crash("shop-orders")


def test_kubernetes_refuses_another_namespace(cluster: Cluster) -> None:
    """Whatever the settings say. The backend itself would do it."""
    before = cluster.pods()
    elsewhere = KubernetesBackend(cluster.url, "other", cluster.login)

    with pytest.raises(TargetError, match=r'403 .*cannot list resource \\"pods\\"'):
        elsewhere.crash("shop-payments")

    elsewhere.close()
    assert cluster.pods() == before


def test_the_account_may_do_nothing_else(cluster: Cluster) -> None:
    told = cluster.kubectl(f"auth can-i --list --no-headers --namespace shop --as {ACCOUNT}")
    everybody = cluster.kubectl(
        "auth can-i --list --no-headers --namespace shop --as system:serviceaccount:shop:nobody"
    )
    (own,) = set(told.splitlines()) - set(everybody.splitlines())
    assert own.split(maxsplit=1)[0] == "pods"
    assert own.endswith("[list delete]")
    for namespace in ("platform", "other", "kube-system"):
        there = f"auth can-i --list --no-headers --namespace {namespace} --as {ACCOUNT}"
        assert set(cluster.kubectl(there).splitlines()) <= set(everybody.splitlines())


# ---------------------------------------------------------------- a made-up one
@dataclass
class Fake:
    """Answers with `pods`, and `status` for a deletion; keeps what it was asked."""

    pods: list[dict[str, Any]]
    status: int = 200

    def __post_init__(self) -> None:
        self.asked: list[tuple[str, str, str | None]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode().removeprefix("/api/v1/namespaces/shop")
        self.asked.append((request.method, path, request.headers.get("authorization")))
        if request.method == "GET":
            return httpx.Response(200, json={"items": self.pods})
        return httpx.Response(self.status, json={"message": "told by Kubernetes"})


def pod(name: str, service: str) -> dict[str, Any]:
    return {"metadata": {"name": name, "labels": {"app.kubernetes.io/name": service}}}


@pytest.fixture
def login(tmp_path: Path) -> Path:
    (tmp_path / "token").write_text("first\n", encoding="ascii")
    shutil.copy(certifi.where(), tmp_path / "ca.crt")
    return tmp_path


Answer = Callable[[httpx.Request], httpx.Response]


def asking(answer: Answer, login: Path) -> KubernetesBackend:
    return KubernetesBackend("https://it", "shop", login, httpx.MockTransport(answer))


def test_a_label_filter_kubernetes_ignored_would_not_widen_the_choice(login: Path) -> None:
    fake = Fake([pod("a", "shop-payments"), pod("b", "orders-db"), {"metadata": {"name": "c"}}])

    asking(fake, login).crash("shop-payments")

    assert [(method, path) for method, path, _ in fake.asked] == [
        ("GET", "/pods?labelSelector=app.kubernetes.io%2Fname%3Dshop-payments"),
        ("DELETE", "/pods/a?gracePeriodSeconds=0"),
    ]


def test_it_uses_the_token_that_is_there_now(login: Path) -> None:
    """Kubernetes replaces it about once an hour, and refuses the old one."""
    fake = Fake([pod("a", "shop-payments")])
    backend = asking(fake, login)
    backend.crash("shop-payments")
    (login / "token").write_text("second", encoding="ascii")
    backend.crash("shop-payments")

    assert [token for *_, token in fake.asked] == [*["Bearer first"] * 2, *["Bearer second"] * 2]


def test_a_pod_that_is_gone_already_is_no_error(login: Path) -> None:
    pods = [pod("a", "shop-payments"), pod("b", "shop-payments")]
    fake = Fake(pods, status=404)

    asking(fake, login).crash("shop-payments")

    assert [method for method, *_ in fake.asked] == ["GET", "DELETE", "DELETE"]


def test_what_goes_wrong_is_a_failed_fault(login: Path) -> None:
    with pytest.raises(TargetError, match=r"DELETE /pods/a: 500 .*told by Kubernetes"):
        asking(Fake([pod("a", "shop-payments")], status=500), login).crash("shop-payments")

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nobody there", request=request)

    with pytest.raises(TargetError, match="nobody there"):
        asking(unreachable, login).crash("shop-payments")
    (login / "token").unlink()
    with pytest.raises(TargetError, match="token"):
        asking(Fake([]), login).crash("shop-payments")


def test_healing_asks_for_nothing(login: Path) -> None:
    """Kubernetes starts what stopped by itself."""
    fake = Fake([])

    asking(fake, login).ensure_running("shop-payments")

    assert fake.asked == []


@pytest.mark.parametrize(
    ("url", "used", "crashes_in"),
    [
        ("", ("DockerBackend", "a-project"), "Compose project a-project"),
        (
            "https://it",
            ("KubernetesBackend", "https://it", "a-shop"),
            "Kubernetes namespace a-shop",
        ),
    ],
)
def test_the_settings_say_which_backend(
    monkeypatch: pytest.MonkeyPatch, url: str, used: tuple[str, ...], crashes_in: str
) -> None:
    for name in ("DockerBackend", "KubernetesBackend"):
        monkeypatch.setattr(f"chaos_controller.app.{name}", lambda *args, name=name: (name, *args))
    settings = Settings(
        fault_token=SecretStr(TOKEN),
        compose_project="a-project",
        kubernetes_url=url,
        shop_namespace="a-shop",
    )

    chosen: Any = real_targets(settings).backend

    assert chosen == used
    assert settings.crashes_in == crashes_in
