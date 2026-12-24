"""The Helm charts (deploy/helm, ADR 0088), as Helm renders them: that they say the same as
docker-compose.yml, that a pod may do no more than a container there, and that whoever calls
a service is let in, and nobody else."""

import ipaddress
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
UMBRELLAS = ["platform", "shop"]  # each installed under its own name, in a namespace of that name
SERVICES = {
    path.name: umbrella
    for umbrella in UMBRELLAS
    for path in sorted(HELM.glob(f"{umbrella}/charts/*"))
    if path.is_dir()
}
MIGRATIONS = {  # Compose has a container for each
    "correlator": "correlator-migrate",
    "detector": "detector-migrate",
    "log-ingestor": "ingestor-migrate",
    "platform-api": "api-migrate",
    "shop-orders": "orders-migrate",
}
ONLY_METRICS = {"correlator", "detector", "log-ingestor"}  # they answer nothing else
# Without these a service starts, and does without what they are for.
OPTIONAL = {"API_ADMIN_PASSWORD", "DISCORD_WEBHOOK_URL", "FAULT_TOKEN"}

# Named in a NetworkPolicy, and without a chart until 10.3 and 10.4.
PLANNED = {
    "platform/chaos-controller",
    "platform/mlflow",
    "platform/platform-db",
    "platform/redpanda",
    "shop/shop-traffic",
    "shop/toxiproxy",
}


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
    for umbrella in UMBRELLAS:
        done = helm("dependency", "build", str(copy / umbrella))
        assert done.returncode == 0, done.stderr
    return copy


def render(charts: Path, umbrella: str, *values: str) -> list[dict[str, Any]]:
    """With values-local.yaml, for its images, and the other files named."""
    files = [str(charts / umbrella / f"values-{name}.yaml") for name in ("local", *values)]
    done = helm(
        "template", umbrella, str(charts / umbrella), "--namespace", umbrella,
        *(word for file in files for word in ("--values", file)),
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    return [one for one in yaml.safe_load_all(done.stdout) if one]


@pytest.fixture(scope="session")
def rendered(charts: Path) -> dict[str, list[dict[str, Any]]]:
    return {umbrella: render(charts, umbrella) for umbrella in UMBRELLAS}


@pytest.fixture(scope="session")
def made(rendered: dict[str, list[dict[str, Any]]]) -> Callable[[str, str], dict[str, Any]]:
    """What Helm makes for a service, by kind; exactly one of each."""

    def one(kind: str, name: str) -> dict[str, Any]:
        (found,) = [
            x
            for x in rendered[SERVICES[name]]
            if (x["kind"], x["metadata"]["name"]) == (kind, name)
        ]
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


def key(variable: str, umbrella: str) -> str:
    """Where a secret is, as `settings` writes it."""
    return f"{umbrella}, {variable.lower().replace('_', '-')}"


def as_in_compose(service: dict[str, Any], umbrella: str) -> dict[str, str]:
    """Compose's settings with its defaults. What has no default there is a secret here; a
    password inside an address is written as Kubernetes would."""

    def filled(found: re.Match[str]) -> str:
        return f"$({found[1]})" if found[1].endswith("PASSWORD") else found[2]

    return {
        name: key(name, umbrella)
        if value == f"${{{name}:-}}"
        else re.sub(r"\$\{(\w+):-([^}]*)\}", filled, value)
        for name, value in service["environment"].items()
    }


# ---------------------------------------------------------------- the same as in Compose
def same_settings(container: dict[str, Any], compose: dict[str, Any], umbrella: str) -> None:
    ours, theirs = settings(container), as_in_compose(compose, umbrella)
    used = {name for value in ours.values() for name in re.findall(r"\$\((\w+)\)", value)}
    whole = f".{umbrella}.svc.cluster.local"  # the rest of a host's name, where one needs it
    assert {name: value.replace(whole, "") for name, value in ours.items()} == theirs | {
        name: key(name, umbrella) for name in used
    }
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
    same_settings(container, compose, SERVICES[name])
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
    same_settings(container, compose, SERVICES[name])


@pytest.mark.parametrize("name", SERVICES)
def test_a_database_that_is_down_takes_no_service_away(name: str, made: Callable[..., Any]) -> None:
    """It must stay reachable to say what is wrong: the database is asked only at the start
    (ADR 0088)."""
    (container,) = made("Deployment", name)["template"]["spec"]["containers"]
    paths = {
        probe: container[f"{probe}Probe"]["httpGet"]["path"]
        for probe in ("startup", "readiness", "liveness")
    }
    live = "/metrics" if name in ONLY_METRICS else "/healthz"
    started = "/readyz" if name in {"platform-api", "shop-orders"} else live
    assert paths == {"startup": started, "readiness": live, "liveness": live}


@pytest.mark.parametrize("name", SERVICES)
def test_it_does_not_start_without_a_secret_it_needs(name: str, made: Callable[..., Any]) -> None:
    pod = made("Deployment", name)["template"]["spec"]
    for container in [*pod.get("initContainers", []), *pod["containers"]]:
        for one in container["env"]:
            if "valueFrom" in one:
                secret = one["valueFrom"]["secretKeyRef"]
                assert secret["optional"] is (one["name"] in OPTIONAL), one["name"]


# ---------------------------------------------------------------- what a pod may do
@pytest.mark.parametrize("name", SERVICES)
def test_a_pod_may_do_what_kubernetes_calls_restricted(name: str, made: Callable[..., Any]) -> None:
    """The strictest of its Pod Security Standards, and a read-only file system."""
    pod = made("Deployment", name)["template"]["spec"]
    assert pod["securityContext"] == {
        "runAsNonRoot": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert pod["automountServiceAccountToken"] is False
    assert pod["enableServiceLinks"] is False
    assert not {"hostNetwork", "hostPID", "hostIPC"} & set(pod)
    for container in [*pod.get("initContainers", []), *pod["containers"]]:
        assert container["securityContext"] == {
            "readOnlyRootFilesystem": True,
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
        }


@pytest.mark.parametrize("name", SERVICES)
def test_it_can_write_where_it_can_in_compose(name: str, made: Callable[..., Any]) -> None:
    """In /tmp, which is in memory; and the detector its models, which it can fetch again."""
    pod = made("Deployment", name)["template"]["spec"]
    tmp = {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}}
    mounts = [{"name": "tmp", "mountPath": "/tmp"}]  # noqa: S108
    for first in pod.get("initContainers", []):
        assert first["volumeMounts"] == mounts
    folders = [volume.split(":", 1)[1] for volume in COMPOSE[name].get("volumes", [])]
    (container,) = pod["containers"]
    assert container["volumeMounts"] == mounts + [
        {"name": "cache", "mountPath": folder} for folder in folders
    ]
    cache = {"name": "cache", "emptyDir": {"sizeLimit": "256Mi"}}
    assert pod["volumes"] == [tmp] + [cache for _ in folders]


@pytest.mark.parametrize("umbrella", UMBRELLAS)
def test_a_secret_is_named_and_never_made(
    umbrella: str, rendered: dict[str, list[dict[str, Any]]]
) -> None:
    assert {one["kind"] for one in rendered[umbrella]} <= {
        "Deployment",
        "HorizontalPodAutoscaler",
        "NetworkPolicy",
        "PodDisruptionBudget",
        "Service",
    }


@pytest.mark.parametrize("umbrella", UMBRELLAS)
def test_everything_is_in_one_namespace(
    umbrella: str, rendered: dict[str, list[dict[str, Any]]]
) -> None:
    assert {one["metadata"]["namespace"] for one in rendered[umbrella]} == {umbrella}


@pytest.mark.parametrize("name", SERVICES)
def test_a_service_finds_its_own_pods(name: str, made: Callable[..., Any]) -> None:
    deployment = made("Deployment", name)
    own = {"app.kubernetes.io/name": name, "app.kubernetes.io/instance": SERVICES[name]}
    assert deployment["selector"] == {"matchLabels": own}
    assert own.items() <= deployment["template"]["metadata"]["labels"].items()
    assert made("Service", name)["selector"] == own
    assert made("NetworkPolicy", name)["podSelector"] == {"matchLabels": own}


# ---------------------------------------------------------------- how many copies
def test_only_the_api_has_more_than_one_copy(
    made: Callable[..., Any], rendered: dict[str, list[dict[str, Any]]]
) -> None:
    """The others must be alone, or hold a fault or a cart in memory (ADR 0089)."""
    several = {
        one["metadata"]["name"]
        for everything in rendered.values()
        for one in everything
        if one["kind"] in {"HorizontalPodAutoscaler", "PodDisruptionBudget"}
    }
    assert several == {"platform-api"}
    for name in SERVICES:
        # A number in the Deployment would undo the scaler's at every update.
        assert made("Deployment", name).get("replicas") == (None if name in several else 1)


def test_the_api_gets_another_copy_when_it_is_busy(made: Callable[..., Any]) -> None:
    assert made("HorizontalPodAutoscaler", "platform-api") == {
        "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "platform-api"},
        "minReplicas": 1,
        "maxReplicas": 3,
        "metrics": [
            {
                "type": "Resource",
                "resource": {
                    "name": "cpu",
                    "target": {"type": "AverageValue", "averageValue": "500m"},
                },
            }
        ],
    }
    assert made("PodDisruptionBudget", "platform-api") == {
        "maxUnavailable": 1,
        "selector": made("Deployment", "platform-api")["selector"],
    }


def test_on_a_server_the_api_always_has_a_second_copy(charts: Path) -> None:
    (scaler,) = [
        one["spec"]
        for one in render(charts, "platform", "prod")
        if one["kind"] == "HorizontalPodAutoscaler"
    ]
    assert (scaler["minReplicas"], scaler["maxReplicas"]) == (2, 3)


@pytest.mark.parametrize("name", SERVICES)
def test_an_update_leaves_no_gap_or_never_runs_two(name: str, made: Callable[..., Any]) -> None:
    """Who is called is always there; who works alone never overlaps with the next one."""
    deployment = made("Deployment", name)
    assert deployment["strategy"] == (
        {"type": "Recreate"}
        if name in ONLY_METRICS
        else {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}}
    )
    (container,) = deployment["template"]["spec"]["containers"]
    assert container["lifecycle"] == {"preStop": {"sleep": {"seconds": 5}}}


# ---------------------------------------------------------------- who may call whom
def peers(rule: dict[str, Any], side: str, umbrella: str) -> set[tuple[str, int]]:
    """(namespace/name, port) for each that a rule of a NetworkPolicy lets in or out."""
    found = set()
    for peer in rule[side]:
        if "ipBlock" in peer:
            name = "internet"
        else:
            (pod,) = peer["podSelector"]["matchLabels"].values()
            selected = peer.get("namespaceSelector", {"matchLabels": {"": umbrella}})
            (namespace,) = selected["matchLabels"].values()
            name = f"{namespace}/{pod}"
        found |= {(name, port["port"]) for port in rule["ports"]}
    return found


def allowed(
    policy: dict[str, Any], umbrella: str
) -> tuple[set[tuple[str, int]], set[tuple[str, int]]]:
    """Who may call it, and whom it may call."""
    into = {one for rule in policy["ingress"] for one in peers(rule, "from", umbrella)}
    out = {one for rule in policy["egress"] for one in peers(rule, "to", umbrella)}
    return into, out


DNS = {("kube-system/kube-dns", 53)}
INTERNET = {("internet", 443)}


@pytest.mark.parametrize("umbrella", UMBRELLAS)
def test_nobody_may_call_anybody_unless_a_chart_says_so(
    umbrella: str, rendered: dict[str, list[dict[str, Any]]]
) -> None:
    policies = {
        one["metadata"]["name"]: one["spec"]
        for one in rendered[umbrella]
        if one["kind"] == "NetworkPolicy"
    }
    everything = {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
    assert policies.pop("default-deny") == everything
    assert set(policies) == {name for name, where in SERVICES.items() if where == umbrella}
    assert all(one["policyTypes"] == ["Ingress", "Egress"] for one in policies.values())


@pytest.mark.parametrize("name", SERVICES)
def test_a_service_may_call_exactly_what_its_settings_name(
    name: str, made: Callable[..., Any]
) -> None:
    pod, umbrella = made("Deployment", name)["template"]["spec"], SERVICES[name]
    told: dict[str, str] = {}
    for container in [*pod.get("initContainers", []), *pod["containers"]]:
        told |= settings(container)
    named = set()
    for value in told.values():
        for host, port in re.findall(r"(?:^|//|@)([\w.-]+):(\d+)", value):
            pod_name, _, rest = host.partition(".")
            assert rest in {"", f"{umbrella}.svc.cluster.local"}
            named.add((f"{umbrella}/{pod_name}", int(port)))
    outside = INTERNET if "DISCORD_WEBHOOK_URL" in told else set()
    assert allowed(made("NetworkPolicy", name), umbrella)[1] == named | DNS | outside


def test_whoever_calls_a_service_is_let_in_by_it(made: Callable[..., Any]) -> None:
    calls, answers = set(), set()
    for name, umbrella in SERVICES.items():
        into, out = allowed(made("NetworkPolicy", name), umbrella)
        assert {port for _, port in into} <= {made("Service", name)["ports"][0]["port"]}
        me = f"{umbrella}/{name}"
        answers |= {(caller, me, port) for caller, port in into if caller not in PLANNED}
        calls |= {(me, to, port) for to, port in out - DNS - INTERNET if to not in PLANNED}
    assert calls == answers
    assert calls == {
        ("platform/dashboard", "platform/platform-api", 8150),
        ("shop/shop-storefront", "shop/shop-orders", 8101),
        ("shop/shop-orders", "shop/shop-payments", 8102),
    }


def test_the_internet_is_not_the_cluster_nor_the_network_around_it(
    made: Callable[..., Any],
) -> None:
    (block,) = [
        peer["ipBlock"]
        for rule in made("NetworkPolicy", "correlator")["egress"]
        for peer in rule["to"]
        if "ipBlock" in peer
    ]
    assert block["cidr"] == "0.0.0.0/0"
    but = [ipaddress.ip_network(one) for one in block["except"]]
    # k3s's pods and services, Docker, a home's router, a cloud machine's own data.
    for near in ("10.42.0.7", "10.43.0.1", "172.18.0.2", "192.168.1.1", "169.254.169.254"):
        assert any(ipaddress.ip_address(near) in network for network in but), near
    assert not any(ipaddress.ip_address("162.159.135.232") in network for network in but)


# ---------------------------------------------------------------- what Helm refuses
@pytest.mark.parametrize(
    ("args", "why"),
    [
        ([], r"global\.images\.shop-\w+: which image to run"),
        (["--set", "shop-orders.probe.live=/"], "shop-orders: no such setting: probe"),
        (
            ["--set", "shop-orders.single=true,shop-orders.scale.max=2"],
            "shop-orders: scale and single contradict each other",
        ),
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
    used = set()
    for umbrella in UMBRELLAS:
        done = helm("template", str(charts / umbrella), "--values", str(tmp_path / "images.yaml"))
        assert done.returncode == 0, done.stderr
        used |= set(re.findall(r'image: "(.*)"', done.stdout))
    assert used == set(images.values())
