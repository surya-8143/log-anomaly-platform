"""The Helm charts (deploy/helm, ADR 0088), as Helm renders them: that they say the same as
docker-compose.yml, that a pod may do no more than a container there, and that whoever calls
a service is let in, and nobody else."""

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from deploy_testing import ROOT

HELM = ROOT / "deploy/helm"
COMPOSE: dict[str, dict[str, Any]] = yaml.safe_load(
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
)["services"]
SERVICES = sorted(path.name for path in HELM.glob("shop/charts/*") if path.is_dir())
MIGRATIONS = {"shop-orders": "orders-migrate"}  # Compose has a container for each

# Named in a NetworkPolicy, and without a chart until 10.2 is done and 10.3.
PLANNED = {"toxiproxy", "shop-traffic", "platform/chaos-controller"}


def helm(*args: str) -> subprocess.CompletedProcess[str]:
    program = shutil.which("helm")
    assert program, "this test needs helm (https://helm.sh)"
    return subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
        [program, *args], capture_output=True, encoding="utf-8", check=False
    )


@pytest.fixture(scope="session")
def charts(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A copy, with the library packed as it is now: one packed earlier may be older."""
    copy = tmp_path_factory.mktemp("charts") / "helm"
    shutil.copytree(HELM, copy, ignore=shutil.ignore_patterns("*.tgz"))
    done = helm("dependency", "build", str(copy / "shop"))
    assert done.returncode == 0, done.stderr
    return copy


@pytest.fixture(scope="session")
def rendered(charts: Path) -> list[dict[str, Any]]:
    done = helm(
        "template", "shop", str(charts / "shop"), "--namespace", "shop",
        "--values", str(charts / "shop/values-local.yaml"),
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    return [one for one in yaml.safe_load_all(done.stdout) if one]


@pytest.fixture(scope="session")
def made(rendered: list[dict[str, Any]]) -> Callable[[str, str], dict[str, Any]]:
    """What Helm makes, by kind and name; exactly one of each."""

    def one(kind: str, name: str) -> dict[str, Any]:
        (found,) = [x for x in rendered if (x["kind"], x["metadata"]["name"]) == (kind, name)]
        spec: dict[str, Any] = found["spec"]
        return spec

    return one


def settings(container: dict[str, Any]) -> dict[str, str]:
    """The environment of a container; for one that is a secret, `secret`, `key`."""
    told = {}
    for one in container["env"]:
        secret = one.get("valueFrom", {}).get("secretKeyRef")
        told[one["name"]] = f"{secret['name']}, {secret['key']}" if secret else one["value"]
    return told


def as_in_compose(service: dict[str, Any]) -> dict[str, str]:
    """Compose's settings with its defaults, a password written as Kubernetes would."""

    def filled(found: re.Match[str]) -> str:
        return f"$({found[1]})" if found[1].endswith("PASSWORD") else found[2]

    return {
        name: re.sub(r"\$\{(\w+):-([^}]*)\}", filled, value)
        for name, value in service["environment"].items()
    }


# ---------------------------------------------------------------- the same as in Compose
def same_settings(container: dict[str, Any], compose: dict[str, Any]) -> None:
    ours, theirs = settings(container), as_in_compose(compose)
    used = {name for value in ours.values() for name in re.findall(r"\$\((\w+)\)", value)}
    assert set(ours) - used == set(theirs)
    for name, value in theirs.items():
        if name == "FAULT_TOKEN":
            assert ours[name] == "shop, fault-token"
        else:
            assert ours[name] == value
    # Kubernetes fills in a variable only if it was named before.
    names = [one["name"] for one in container["env"]]
    for name, value in ours.items():
        for before in re.findall(r"\$\((\w+)\)", value):
            assert names.index(before) < names.index(name)


@pytest.mark.parametrize("name", SERVICES)
def test_a_service_runs_as_in_compose(name: str, made: Callable[..., Any]) -> None:
    pod = made("Deployment", name)["template"]["spec"]
    (container,) = pod["containers"]
    compose = COMPOSE[name]
    assert container["image"] == compose["image"]
    same_settings(container, compose)
    assert container["resources"]["limits"] == {"memory": compose["mem_limit"].upper() + "i"}
    port = int(compose["ports"][0].rsplit(":", 1)[1])
    assert container["ports"] == [{"name": "http", "containerPort": port}]
    assert made("Service", name)["ports"] == [{"name": "http", "port": port, "targetPort": "http"}]


@pytest.mark.parametrize("name", SERVICES)
def test_a_migration_runs_first_with_only_its_own_settings(
    name: str, made: Callable[..., Any]
) -> None:
    first = made("Deployment", name)["template"]["spec"].get("initContainers", [])
    if name not in MIGRATIONS:
        assert first == []
        return
    (container,) = first
    compose = COMPOSE[MIGRATIONS[name]]
    assert container["command"] == compose["command"]
    assert container["image"] == compose["image"]
    same_settings(container, compose)


# ---------------------------------------------------------------- what a pod may do
def test_a_pod_may_do_what_kubernetes_calls_restricted(rendered: list[dict[str, Any]]) -> None:
    """The strictest of its Pod Security Standards, and a read-only file system."""
    pods = [one["spec"]["template"]["spec"] for one in rendered if "template" in one["spec"]]
    assert len(pods) == len(SERVICES)
    for pod in pods:
        assert pod["securityContext"] == {
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        }
        assert pod["automountServiceAccountToken"] is False
        assert pod["enableServiceLinks"] is False
        assert not {"hostNetwork", "hostPID", "hostIPC"} & set(pod)
        assert pod["volumes"] == [
            {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}}
        ]
        for container in [*pod.get("initContainers", []), *pod["containers"]]:
            assert container["securityContext"] == {
                "readOnlyRootFilesystem": True,
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
            }
            assert container["volumeMounts"] == [{"name": "tmp", "mountPath": "/tmp"}]  # noqa: S108


def test_a_secret_is_named_and_never_made(rendered: list[dict[str, Any]]) -> None:
    assert {one["kind"] for one in rendered} == {"Deployment", "Service", "NetworkPolicy"}


def test_everything_is_in_the_shops_namespace(rendered: list[dict[str, Any]]) -> None:
    assert {one["metadata"]["namespace"] for one in rendered} == {"shop"}


@pytest.mark.parametrize("name", SERVICES)
def test_a_service_finds_its_own_pods(name: str, made: Callable[..., Any]) -> None:
    deployment = made("Deployment", name)
    own = {"app.kubernetes.io/name": name, "app.kubernetes.io/instance": "shop"}
    assert deployment["selector"] == {"matchLabels": own}
    assert own.items() <= deployment["template"]["metadata"]["labels"].items()
    assert made("Service", name)["selector"] == own
    assert made("NetworkPolicy", name)["podSelector"] == {"matchLabels": own}


def test_a_database_that_is_down_takes_no_service_away(made: Callable[..., Any]) -> None:
    """The orders service must stay reachable to say what is wrong (ADR 0088)."""
    (container,) = made("Deployment", "shop-orders")["template"]["spec"]["containers"]
    paths = {
        name: container[f"{name}Probe"]["httpGet"]["path"]
        for name in ("startup", "readiness", "liveness")
    }
    assert paths == {"startup": "/readyz", "readiness": "/healthz", "liveness": "/healthz"}


# ---------------------------------------------------------------- who may call whom
def peers(rule: dict[str, Any], side: str) -> set[tuple[str, int]]:
    """(name or namespace/name, port) for each that a rule of a NetworkPolicy lets in or out."""
    found = set()
    for peer in rule[side]:
        name = next(iter(peer["podSelector"]["matchLabels"].values()))
        if "namespaceSelector" in peer:
            (namespace,) = peer["namespaceSelector"]["matchLabels"].values()
            name = f"{namespace}/{name}"
        found |= {(name, port["port"]) for port in rule["ports"]}
    return found


def allowed(policy: dict[str, Any]) -> tuple[set[tuple[str, int]], set[tuple[str, int]]]:
    """Who may call it, and whom it may call."""
    into = {one for rule in policy["ingress"] for one in peers(rule, "from")}
    out = {one for rule in policy["egress"] for one in peers(rule, "to")}
    return into, out


DNS = {("kube-system/kube-dns", 53)}


def test_nobody_may_call_anybody_unless_a_chart_says_so(made: Callable[..., Any]) -> None:
    everything = {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
    assert made("NetworkPolicy", "default-deny") == everything
    for name in SERVICES:
        assert made("NetworkPolicy", name)["policyTypes"] == ["Ingress", "Egress"]


@pytest.mark.parametrize("name", SERVICES)
def test_a_service_may_call_exactly_what_its_settings_name(
    name: str, made: Callable[..., Any]
) -> None:
    pod = made("Deployment", name)["template"]["spec"]
    (container,) = pod["containers"]
    urls = " ".join(settings(container).values())
    named = {(host, int(port)) for host, port in re.findall(r"(?://|@)([\w-]+):(\d+)", urls)}
    assert allowed(made("NetworkPolicy", name))[1] == named | DNS


def test_whoever_calls_a_service_is_let_in_by_it(made: Callable[..., Any]) -> None:
    calls, answers = set(), set()
    for name in SERVICES:
        into, out = allowed(made("NetworkPolicy", name))
        assert {port for _, port in into} == {made("Service", name)["ports"][0]["port"]}
        answers |= {(caller, name, port) for caller, port in into if caller not in PLANNED}
        calls |= {(name, to, port) for to, port in out - DNS if to not in PLANNED}
    assert calls == answers
    assert calls == {
        ("shop-storefront", "shop-orders", 8101),
        ("shop-orders", "shop-payments", 8102),
    }


# ---------------------------------------------------------------- what Helm refuses
@pytest.mark.parametrize(
    ("args", "why"),
    [
        ([], r"global\.images\.shop-\w+: which image to run"),
        (["--set", "shop-orders.probe.live=/"], "shop-orders: no such setting: probe"),
    ],
)
def test_a_mistake_in_the_settings_stops_helm(charts: Path, args: list[str], why: str) -> None:
    values = ["--values", str(charts / "shop/values-local.yaml")] if args else []
    done = helm("template", "shop", str(charts / "shop"), *values, *args)
    assert done.returncode != 0
    assert re.search(why, done.stderr)


def test_the_published_images_can_be_run_by_their_digest(charts: Path, tmp_path: Path) -> None:
    """As on the branch `deploy` (ADR 0085)."""
    images = {name: f"ghcr.io/x/y/{name}:{'a' * 40}@sha256:{'b' * 64}" for name in SERVICES}
    (tmp_path / "images.yaml").write_text(yaml.safe_dump({"global": {"images": images}}))
    done = helm("template", str(charts / "shop"), "--values", str(tmp_path / "images.yaml"))
    assert done.returncode == 0, done.stderr
    assert set(re.findall(r'image: "(.*)"', done.stdout)) == set(images.values())
