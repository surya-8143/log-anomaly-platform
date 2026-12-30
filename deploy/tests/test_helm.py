"""The Helm charts (deploy/helm, ADR 0088), as Helm renders them: that they say the same as
docker-compose.yml, that a pod may do no more than a container there, and that whoever calls
a service is let in, and nobody else."""

import ipaddress
import json
import re
import shutil
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import server
import yaml

from chaos_controller.backend import LOGIN, SHOP_SERVICES
from deploy_testing import HELM, RELEASES, ROOT, helm
from logad import cli
from logad.unattended import LONGEST_RUN_S
from platform_api.retraining import LONGEST

COMPOSE: dict[str, dict[str, Any]] = yaml.safe_load(
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
)["services"]
UMBRELLAS = ["observability", "platform", "shop"]
TIMED = {"retraining": "platform"}  # no service: it runs at certain times, and ends (ADR 0107)
SERVICES = {
    path.name: umbrella
    for umbrella in UMBRELLAS
    for path in sorted(HELM.glob(f"{umbrella}/charts/*"))
    if path.is_dir() and path.name not in TIMED
}
MIGRATIONS = {  # Compose has a container for each
    "chaos-controller": "chaos-migrate",
    "correlator": "correlator-migrate",
    "detector": "detector-migrate",
    "log-ingestor": "ingestor-migrate",
    "platform-api": "api-migrate",
    "shop-orders": "orders-migrate",
}
ONLY_METRICS = {"correlator", "detector", "log-ingestor"}  # they answer nothing else
SETUPS = {"redpanda": "redpanda-init"}  # and for what runs once a service answers
OURS = {
    name
    for name in (*SERVICES, *TIMED)
    if COMPOSE[name]["image"].startswith("log-anomaly-platform/")
}
# Two at once would do the work twice, or heal each other's faults.
ALONE = {*ONLY_METRICS, "chaos-controller", "shop-traffic"}
CALLED_BY_NOBODY = {"shop-traffic"}
# Compose publishes another port of these on the laptop, or none.
INSIDE = {"mlflow-db": 5432, "orders-db": 5432, "redpanda": 9092}
COPIES = {"platform-api": "platform-api-copies"}  # a second name, which leads to each copy
# In Compose there are no namespaces: any name is found from anywhere.
LOOKS_IN = {"prometheus": ["shop", "platform"]}
POSTGRES = sorted(name for name in SERVICES if COMPOSE[name]["image"].startswith("postgres:"))
# Kept on a volume in Compose; here in memory, since it can be fetched again.
FETCHED = {"detector"}
# Without these a service starts, and does without what they are for.
OPTIONAL = {"API_ADMIN_PASSWORD", "DISCORD_WEBHOOK_URL", "FAULT_TOKEN"}

# May talk to Kubernetes (ADR 0092), in place of Docker: its settings for the one, and Compose's
# for the other.
KNOWN_TO_KUBERNETES = {"chaos-controller"}
FOR_KUBERNETES = {"KUBERNETES_URL": "https://kubernetes.default.svc:443", "SHOP_NAMESPACE": "shop"}
FOR_DOCKER = {"COMPOSE_PROJECT"}

# The way in from the internet (ADR 0098). Compose has none: its pages are for the laptop only.
ENTRANCE = "kube-system/traefik"
PUBLIC = ("platform/dashboard", 8080)
ALL_PODS = "10.42.0.0/16"  # k3s gives them these addresses


def render(
    charts: Path, umbrella: str, *values: str, more: tuple[str, ...] = ()
) -> list[dict[str, Any]]:
    """With values-local.yaml, for its images, the other files named, and more words for Helm."""
    local = (charts / umbrella / "values-local.yaml").exists()
    names = [*(["local"] if local else []), *values]
    files = [str(charts / umbrella / f"values-{name}.yaml") for name in names]
    done = helm(
        "template", umbrella, str(charts / umbrella), "--namespace", umbrella,
        *(word for file in files for word in ("--values", file)), *more,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    return [one for one in yaml.safe_load_all(done.stdout) if one]


@pytest.fixture(scope="session")
def rendered(charts: Path) -> dict[str, list[dict[str, Any]]]:
    return {release: render(charts, release) for release in RELEASES}


@pytest.fixture(scope="session")
def made(rendered: dict[str, list[dict[str, Any]]]) -> Callable[[str, str], dict[str, Any]]:
    """What Helm makes for a service, by kind; exactly one of each. A workload is what runs
    its pod, of either kind."""

    def one(kind: str, name: str) -> dict[str, Any]:
        kinds = {"Deployment", "StatefulSet"} if kind == "Workload" else {kind}
        (found,) = [
            x
            for x in rendered[SERVICES[name]]
            if x["kind"] in kinds and x["metadata"]["name"] == name
        ]
        spec: dict[str, Any] = found["spec"]
        return spec

    return one


@pytest.fixture(scope="session")
def setups(rendered: dict[str, list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    """The pod of what runs once a service answers, by the service's name."""
    return {
        one["metadata"]["labels"]["app.kubernetes.io/name"].removesuffix("-setup"): one["spec"][
            "template"
        ]["spec"]
        for everything in rendered.values()
        for one in everything
        if one["kind"] == "Job"
    }


def settings(container: dict[str, Any]) -> dict[str, str]:
    """The environment of a container; for one that is a secret, `secret`, `key`."""
    told = {}
    for one in container.get("env", []):
        secret = one.get("valueFrom", {}).get("secretKeyRef")
        told[one["name"]] = f"{secret['name']}, {secret['key']}" if secret else one["value"]
    return told


def key(variable: str, umbrella: str) -> str:
    """Where a secret is, as `settings` writes it."""
    return f"{umbrella}, {variable.lower().replace('_', '-')}"


def as_in_compose(service: dict[str, Any], umbrella: str) -> dict[str, str]:
    """Compose's settings with its defaults. What has no default there is a secret here, and so
    is a password; one inside an address is written as Kubernetes would. The shoppers' own
    defaults are in their program (loadtest/src/settings.ts)."""

    def filled(found: re.Match[str]) -> str:
        return f"$({found[1]})" if found[1].endswith("PASSWORD") else found[2]

    def one(name: str, value: str) -> str:
        whole = re.fullmatch(r"\$\{(\w+):-([^}]*)\}", value)
        if whole and (whole.groups() == (name, "") or whole[1].endswith("PASSWORD")):
            return key(whole[1], umbrella)
        return re.sub(r"\$\{(\w+):-([^}]*)\}", filled, value)

    return {
        name: one(name, value)
        for name, value in service.get("environment", {}).items()
        if value != f"${{{name}:-}}" or not name.startswith("TRAFFIC_")
    }


# ---------------------------------------------------------------- the same as in Compose
def same_memory(container: dict[str, Any], compose: dict[str, Any]) -> None:
    limit = re.fullmatch(r"(\d+)([mg])", compose["mem_limit"])
    assert limit
    assert container["resources"]["limits"] == {"memory": f"{limit[1]}{limit[2].upper()}i"}


def volumes(compose: dict[str, Any]) -> list[tuple[str, str]]:
    """What a container has mounted: a volume's name or a path here, and where."""
    told = [one.split(":") for one in compose.get("volumes", [])]
    return [(what, where) for what, where, *_ in told]


def files(compose: dict[str, Any]) -> dict[str, str]:
    """The files of this repository that a container reads, by where it finds them."""
    found: dict[str, str] = {}
    for what, where in volumes(compose):
        if what.startswith("./"):
            here = ROOT / what
            each = {f"{where}/{one.name}": one for one in here.iterdir()} if here.is_dir() else {}
            found |= {
                path: one.read_text(encoding="utf-8")
                for path, one in (each or {where: here}).items()
            }
    return found


NAMESPACE = r"\.(shop|platform)\.svc\.cluster\.local"


def same_settings(container: dict[str, Any], compose: dict[str, Any], umbrella: str) -> None:
    ours, theirs = settings(container), as_in_compose(compose, umbrella)
    ours.pop("PGDATA", None)  # see test_postgres_keeps_its_files_on_the_disk
    used = {name for value in ours.values() for name in re.findall(r"\$\((\w+)\)", value)}
    if "KUBERNETES_URL" in ours:
        assert {name: ours.pop(name) for name in FOR_KUBERNETES} == FOR_KUBERNETES
        assert {name for name in FOR_DOCKER if theirs.pop(name, None)} == FOR_DOCKER
    if "API_URL" in ours:  # the dashboard: in Compose nobody stands in front of it
        assert ours.pop("TRUSTED_PROXY") == ALL_PODS
    # The rest of a host's name, for one in another namespace.
    assert {name: re.sub(NAMESPACE, "", value) for name, value in ours.items()} == theirs | {
        name: key(name, umbrella) for name in used
    }
    # Kubernetes fills in a variable only if it was named before.
    names = [one["name"] for one in container.get("env", [])]
    for name, value in ours.items():
        for before in re.findall(r"\$\((\w+)\)", value):
            assert names.index(before) < names.index(name)


@pytest.mark.parametrize("chart", [*RELEASES, "library"])
def test_helm_has_nothing_to_say_against_a_chart(charts: Path, chart: str) -> None:
    """`helm lint` also tells of values that are missing, which a template leaves empty."""
    local = charts / chart / "values-local.yaml"
    values = ["--values", str(local)] if local.exists() else []

    done = helm("lint", "--strict", str(charts / chart), *values)

    assert done.returncode == 0, done.stdout
    assert "1 chart(s) linted, 0 chart(s) failed" in done.stdout


@pytest.mark.parametrize("name", SERVICES)
def test_a_service_runs_as_in_compose(name: str, made: Callable[..., Any]) -> None:
    pod = made("Workload", name)["template"]["spec"]
    (container,) = pod["containers"]
    compose = COMPOSE[name]
    assert container["image"] == compose["image"]
    same_settings(container, compose, SERVICES[name])
    # Redpanda tells its whole name to those who call it, for the one from another namespace.
    assert [re.sub(NAMESPACE, "", one) for one in container.get("args", [])] == compose.get(
        "command", []
    )
    same_memory(container, compose)
    if name in CALLED_BY_NOBODY:
        assert "ports" not in container
        assert "ports" not in compose
        return
    port = INSIDE.get(name) or int(compose["ports"][0].rsplit(":", 1)[1])
    first, *more = container["ports"]
    assert first == {"name": "main", "containerPort": port}
    assert made("Service", name) == {
        "selector": made("Service", name)["selector"],  # and no type: reached from inside only
        "ports": [
            {"name": one["name"], "port": one["containerPort"], "targetPort": one["name"]}
            for one in (first, *more)
        ],
    }


@pytest.mark.parametrize("name", SERVICES)
def test_a_name_is_looked_for_where_the_service_is(name: str, made: Callable[..., Any]) -> None:
    pod = made("Workload", name)["template"]["spec"]
    where = [f"{one}.svc.cluster.local" for one in LOOKS_IN.get(name, [])]
    assert pod.get("dnsConfig") == ({"searches": where} if where else None)


def test_each_copy_of_the_api_can_be_reached(rendered: dict[str, list[dict[str, Any]]]) -> None:
    """Through its Service, Prometheus would ask one of them, and another the next time."""
    ((name, second),) = COPIES.items()
    assert COMPOSE[name]["networks"] == {"default": {"aliases": [second]}}
    (copies,) = [
        one["spec"]
        for one in rendered[SERVICES[name]]
        if (one["kind"], one["metadata"]["name"]) == ("Service", second)
    ]
    own = {"app.kubernetes.io/name": name, "app.kubernetes.io/instance": SERVICES[name]}
    config = yaml.safe_load(files(COMPOSE["prometheus"])["/etc/prometheus/prometheus.yml"])
    asked = {
        name
        for job in config["scrape_configs"]
        for one in job.get("dns_sd_configs", [])
        for name in one["names"]
    }
    assert asked == {second}
    # One that is not ready is the one to hear of.
    assert copies == {"clusterIP": "None", "publishNotReadyAddresses": True, "selector": own}


@pytest.mark.parametrize("name", SERVICES)
def test_a_migration_runs_first_with_only_its_own_settings(
    name: str, made: Callable[..., Any]
) -> None:
    first = made("Workload", name)["template"]["spec"].get("initContainers", [])
    if name not in MIGRATIONS:
        assert first == []
        return
    (container,) = first
    compose = COMPOSE[MIGRATIONS[name]]
    assert container["command"] == compose["command"]
    assert container["image"] == compose["image"]
    same_settings(container, compose, SERVICES[name])


@pytest.mark.parametrize("name", SERVICES)
def test_the_files_are_those_that_compose_mounts(
    name: str,
    made: Callable[..., Any],
    setups: dict[str, Any],
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    """Helm needs copies of them inside the chart."""
    texts = {
        one["metadata"]["name"]: one["data"]
        for one in rendered[SERVICES[name]]
        if one["kind"] == "ConfigMap"
    }

    def seen(pod: dict[str, Any]) -> dict[str, str]:
        (container,) = pod["containers"]
        (source,) = [one["configMap"]["name"] for one in pod["volumes"] if "configMap" in one] or [
            None
        ]
        return {
            one["mountPath"]: texts[source][one["subPath"]]
            for one in container["volumeMounts"]
            if one["name"] == "files"
        }

    mounted = files(COMPOSE[name])
    if name == "shop-traffic":  # Compose mounts the whole folder, with the load tests' scripts
        mounted = imported(mounted, "/scripts/src/traffic.ts")
    assert seen(made("Workload", name)["template"]["spec"]) == mounted
    if name in SETUPS:
        assert seen(setups[name]) == files(COMPOSE[SETUPS[name]]) != {}


def imported(scripts: dict[str, str], first: str) -> dict[str, str]:
    """A script and those that it needs, and that those need."""
    found: dict[str, str] = {}
    left = [first]
    while left:
        path = left.pop()
        found[path] = scripts[path]
        folder = path.rsplit("/", 1)[0]
        for name in re.findall(r'from "\./([\w.-]+)"', scripts[path]):
            if f"{folder}/{name}" not in found:
                left.append(f"{folder}/{name}")
    return found


def test_what_runs_once_a_service_answers_is_as_in_compose(setups: dict[str, Any]) -> None:
    assert set(setups) == set(SETUPS)
    for name, pod in setups.items():
        (container,) = pod["containers"]
        compose = COMPOSE[SETUPS[name]]
        assert container["command"] == compose["entrypoint"]
        assert container["image"] == compose["image"]
        same_settings(container, compose, SERVICES[name])
        same_memory(container, compose)


def test_a_changed_file_starts_a_new_pod(
    charts: Path, rendered: dict[str, list[dict[str, Any]]], tmp_path: Path
) -> None:
    """A program reads its files once, when it starts."""

    def pod(everything: list[dict[str, Any]]) -> dict[str, Any]:
        (one,) = [
            x
            for x in everything
            if (x["kind"], x["metadata"]["name"]) == ("Deployment", "toxiproxy")
        ]
        template: dict[str, Any] = one["spec"]["template"]
        return template

    changed = tmp_path / "helm"
    shutil.copytree(charts, changed)
    file = changed / "shop/charts/toxiproxy/files/toxiproxy.json"
    file.write_text(file.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert pod(render(changed, "shop")) != pod(rendered["shop"])


def test_a_changed_setup_is_a_new_job(
    charts: Path, rendered: dict[str, list[dict[str, Any]]], tmp_path: Path
) -> None:
    """Kubernetes refuses to change one that is there."""

    def job(everything: list[dict[str, Any]]) -> str:
        (one,) = [x for x in everything if x["kind"] == "Job"]
        name: str = one["metadata"]["name"]
        return name

    changed = tmp_path / "helm"
    shutil.copytree(charts, changed)
    script = changed / "platform/charts/redpanda/files/create-topics.sh"
    script.write_text(script.read_text(encoding="utf-8") + "# more\n", encoding="utf-8")
    assert job(render(changed, "platform")) != job(rendered["platform"])


@pytest.mark.parametrize("name", SERVICES)
def test_a_database_that_is_down_takes_no_service_away(name: str, made: Callable[..., Any]) -> None:
    """It must stay reachable to say what is wrong: the database is asked only at the start
    (ADR 0088)."""
    workload = made("Workload", name)
    (container,) = workload["template"]["spec"]["containers"]
    asked: dict[str, Any] = {
        kind.removesuffix("Probe"): probe["httpGet"]["path"]
        if "httpGet" in probe
        else probe["exec"]["command"]
        for kind, probe in container.items()
        if kind.endswith("Probe")
    }
    if name in CALLED_BY_NOBODY:
        assert asked == {}
        assert "healthcheck" not in COMPOSE[name]
        return
    ready: Any = "/metrics" if name in ONLY_METRICS else "/healthz"
    started = "/readyz" if name in {"platform-api", "shop-orders"} else None
    if name not in OURS:  # what Compose asks
        how, *command = COMPOSE[name]["healthcheck"]["test"]
        ready = command if how == "CMD" else ["/bin/sh", "-c", *command]
    elif name == "mlflow":
        ready = "/health"
    live = "/metrics" if "logging" in COMPOSE[name] else ready
    expected = {"startup": started or ready, "readiness": ready, "liveness": live}
    if "volumeClaimTemplates" in workload:
        # A database that is slow would only get slower by starting again.
        del expected["liveness"]
    assert asked == expected


@pytest.mark.parametrize("name", [name for name in SERVICES if "logging" in COMPOSE[name]])
def test_the_shop_is_asked_as_often_as_in_compose(name: str, made: Callable[..., Any]) -> None:
    """Each answer of /healthz is a line, and how many of them come in a minute is one of the
    numbers that the detector's models look at (ADR 0091)."""
    (container,) = made("Workload", name)["template"]["spec"]["containers"]
    every = [
        probe["periodSeconds"]
        for kind in ("readinessProbe", "livenessProbe")
        if (probe := container[kind])["httpGet"]["path"] != "/metrics"  # which is not logged
    ]
    assert [f"{seconds}s" for seconds in every] == [COMPOSE[name]["healthcheck"]["interval"]]


@pytest.mark.parametrize("name", SERVICES)
def test_it_does_not_start_without_a_secret_it_needs(name: str, made: Callable[..., Any]) -> None:
    pod = made("Workload", name)["template"]["spec"]
    for container in [*pod.get("initContainers", []), *pod["containers"]]:
        for one in container.get("env", []):
            if "valueFrom" in one:
                secret = one["valueFrom"]["secretKeyRef"]
                # Without the shop's token the chaos controller could do nothing.
                without = one["name"] in OPTIONAL and name != "chaos-controller"
                assert secret["optional"] is without, one["name"]


# ---------------------------------------------------------------- what a pod may do
@pytest.mark.parametrize("name", SERVICES)
def test_a_pod_may_do_what_kubernetes_calls_restricted(name: str, made: Callable[..., Any]) -> None:
    """The strictest of its Pod Security Standards, and a read-only file system."""
    workload = made("Workload", name)
    pod = workload["template"]["spec"]
    strict(pod, login=name in KNOWN_TO_KUBERNETES)
    user = pod["securityContext"].get("runAsUser")
    if "volumeClaimTemplates" in workload:
        assert pod["securityContext"]["fsGroup"] == user is not None
        # Otherwise every start would open Postgres' files to its group, and it would refuse.
        assert pod["securityContext"]["fsGroupChangePolicy"] == "OnRootMismatch"
    # Our images name their user by number (test_containers.py), the others do not.
    assert user is not None or name in OURS
    if name == "mlflow":
        assert f"\nUSER {user}\n" in (ROOT / "deploy/mlflow/Dockerfile").read_text(encoding="utf-8")


def test_what_runs_once_a_service_answers_may_do_no_more(setups: dict[str, Any]) -> None:
    for pod in setups.values():
        strict(pod)


def strict(pod: dict[str, Any], *, login: bool = False) -> None:
    told = pod["securityContext"]
    assert told["runAsNonRoot"] is True
    assert told["seccompProfile"] == {"type": "RuntimeDefault"}
    assert told.get("runAsUser") != 0
    assert set(told) <= {
        "runAsNonRoot",
        "seccompProfile",
        "runAsUser",
        "runAsGroup",
        "fsGroup",
        "fsGroupChangePolicy",
    }
    kinds = {kind for one in pod["volumes"] for kind in one}
    assert kinds - {"projected"} <= {"name", "emptyDir", "configMap"}
    assert ("projected" in kinds) is login
    assert ("serviceAccountName" in pod) is login
    assert pod["automountServiceAccountToken"] is False
    assert pod["enableServiceLinks"] is False
    assert not {"hostNetwork", "hostPID", "hostIPC"} & set(pod)
    for container in [*pod.get("initContainers", []), *pod["containers"]]:
        assert container["securityContext"] == {
            "readOnlyRootFilesystem": True,
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
        }


def writable(container: dict[str, Any]) -> dict[str, str]:
    """The volumes that it can write to, by where they are."""
    return {
        one["mountPath"]: one["name"]
        for one in container["volumeMounts"]
        if not one.get("readOnly")
    }


@pytest.mark.parametrize("name", SERVICES)
def test_it_can_write_where_it_can_in_compose(name: str, made: Callable[..., Any]) -> None:
    """In /tmp, which is in memory, and on its volume, which is a disk of its own."""
    workload = made("Workload", name)
    pod = workload["template"]["spec"]
    for first in pod.get("initContainers", []):
        assert writable(first) == {"/tmp": "tmp"}  # noqa: S108
    (container,) = pod["containers"]
    mounts = writable(container)
    memory = {"medium": "Memory", "sizeLimit": "64Mi"}
    in_memory = {one["name"] for one in pod["volumes"] if one.get("emptyDir") == memory}
    assert in_memory == {one["name"] for one in pod["volumes"] if "emptyDir" in one}
    kept = [where for what, where in volumes(COMPOSE[name]) if not what.startswith(("./", "/"))]
    disks = [mount for mount, volume in mounts.items() if volume == "data"]
    assert disks == ([] if name in FETCHED else kept)
    claims = workload.get("volumeClaimTemplates", [])
    assert [one["metadata"]["name"] for one in claims] == ["data" for _ in disks]
    assert all(one["spec"]["accessModes"] == ["ReadWriteOnce"] for one in claims)
    scratch = {mount for mount, volume in mounts.items() if volume in in_memory}
    assert scratch - {"/tmp"} == {  # noqa: S108
        "detector": set(kept),
        "grafana": {"/var/lib/grafana"},  # its database, made anew at each start
        "redpanda": {"/etc/redpanda"},  # where it writes its settings at each start
        **{name: {"/var/run/postgresql"} for name in POSTGRES},
    }.get(name, set())


def test_who_has_a_disk_is_a_stateful_set(rendered: dict[str, list[dict[str, Any]]]) -> None:
    """Of a Deployment, two pods could have the disk at once."""
    kinds = {
        one["metadata"]["name"]: one["kind"]
        for everything in rendered.values()
        for one in everything
        if one["kind"] in {"Deployment", "StatefulSet"}
    }
    with_disk = {*POSTGRES, "mlflow", "prometheus", "redpanda"}
    assert kinds == {
        name: "StatefulSet" if name in with_disk else "Deployment" for name in SERVICES
    }


def test_a_broken_update_can_be_taken_back(rendered: dict[str, list[dict[str, Any]]]) -> None:
    """With Kubernetes' default the broken pod stays, until somebody deletes it (ADR 0090)."""
    for everything in rendered.values():
        for one in everything:
            if one["kind"] == "StatefulSet":
                assert one["spec"]["podManagementPolicy"] == "Parallel"


@pytest.mark.parametrize("name", POSTGRES)
def test_postgres_keeps_its_files_on_the_disk(name: str, made: Callable[..., Any]) -> None:
    """Its image declares this very folder a volume that is gone with the pod. A disk mounted
    above it would be hidden, and everything lost at the next start, without an error."""
    (container,) = made("Workload", name)["template"]["spec"]["containers"]
    (disk,) = [one["mountPath"] for one in container["volumeMounts"] if one["name"] == "data"]
    assert disk == "/var/lib/postgresql/data"
    assert settings(container)["PGDATA"] == f"{disk}/pgdata"


@pytest.mark.parametrize("umbrella", RELEASES)
def test_a_secret_is_named_and_never_made(
    umbrella: str, rendered: dict[str, list[dict[str, Any]]]
) -> None:
    assert {one["kind"] for one in rendered[umbrella]} <= {
        "ConfigMap",
        "CronJob",
        "DaemonSet",
        "Deployment",
        "HorizontalPodAutoscaler",
        "Job",
        "NetworkPolicy",
        "PodDisruptionBudget",
        "Role",
        "RoleBinding",
        "Service",
        "ServiceAccount",
        "StatefulSet",
    }


@pytest.mark.parametrize("umbrella", RELEASES)
def test_everything_is_in_one_namespace(
    umbrella: str, rendered: dict[str, list[dict[str, Any]]]
) -> None:
    assert {one["metadata"]["namespace"] for one in rendered[umbrella]} == {umbrella}


@pytest.mark.parametrize("name", sorted(set(SERVICES) - CALLED_BY_NOBODY))
def test_a_service_finds_its_own_pods(name: str, made: Callable[..., Any]) -> None:
    deployment = made("Workload", name)
    own = {"app.kubernetes.io/name": name, "app.kubernetes.io/instance": SERVICES[name]}
    assert deployment["selector"] == {"matchLabels": own}
    assert own.items() <= deployment["template"]["metadata"]["labels"].items()
    assert made("Service", name)["selector"] == own
    assert made("NetworkPolicy", name)["podSelector"] == {"matchLabels": own}


# ---------------------------------------------------------------- how many copies
def test_who_is_called_by_nobody_has_no_address(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    addresses = {
        one["metadata"]["name"]
        for everything in rendered.values()
        for one in everything
        if one["kind"] == "Service"
    }
    assert addresses == set(SERVICES) - CALLED_BY_NOBODY | set(COPIES.values())


def test_only_the_api_has_more_than_one_copy(
    made: Callable[..., Any], rendered: dict[str, list[dict[str, Any]]]
) -> None:
    """The others must be alone, have a disk, or hold a fault or a cart in memory (ADR 0089)."""
    several = {
        one["metadata"]["name"]
        for everything in rendered.values()
        for one in everything
        if one["kind"] in {"HorizontalPodAutoscaler", "PodDisruptionBudget"}
    }
    assert several == {"platform-api"}
    for name in SERVICES:
        # A number in the Deployment would undo the scaler's at every update.
        assert made("Workload", name).get("replicas") == (None if name in several else 1)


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
        "selector": made("Workload", "platform-api")["selector"],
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
    deployment = made("Workload", name)
    if "volumeClaimTemplates" in deployment:  # a StatefulSet never runs two
        assert "strategy" not in deployment
    elif name in ALONE:
        assert deployment["strategy"] == {"type": "Recreate"}
    else:
        rolling = {"maxSurge": 1, "maxUnavailable": 0}
        assert deployment["strategy"] == {"type": "RollingUpdate", "rollingUpdate": rolling}
    (container,) = deployment["template"]["spec"]["containers"]
    if name not in CALLED_BY_NOBODY:
        assert container["lifecycle"] == {"preStop": {"sleep": {"seconds": 5}}}


# ---------------------------------------------------------------- who may call whom
def peers(rule: dict[str, Any], side: str, umbrella: str) -> set[tuple[str, int]]:
    """(namespace/name, port) for each that a rule of a NetworkPolicy lets in or out."""
    found = set()
    for peer in rule[side]:
        if "ipBlock" in peer:
            name = "internet" if "except" in peer["ipBlock"] else "anywhere"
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
# Kubernetes itself, which is no pod: a rule cannot name it. Its address is found in DNS, and
# leads to the machine, on this port.
KUBERNETES = {("anywhere", 6443)}


@pytest.mark.parametrize("umbrella", RELEASES)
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
    everybody = SERVICES | TIMED
    here = {name for name, where in everybody.items() if where == umbrella} or {umbrella}
    assert set(policies) == here | {f"{name}-setup" for name in here & set(SETUPS)}
    assert all(one["policyTypes"] == ["Ingress", "Egress"] for one in policies.values())


def hosts(container: dict[str, Any], umbrella: str) -> set[tuple[str, int]]:
    """Those in its settings, as (namespace/name, port)."""
    found = set()
    for value in settings(container).values():
        if value == FOR_KUBERNETES["KUBERNETES_URL"]:
            found |= KUBERNETES
            continue
        for host, port in re.findall(r"(?:^|//|@)([\w.-]+):(\d+)", value):
            name, *rest = host.split(".")
            assert rest[1:] in ([], ["svc", "cluster", "local"]), host
            found.add((f"{rest[0] if rest else umbrella}/{name}", int(port)))
    return found


SOURCE = "/etc/grafana/provisioning/datasources/prometheus.yaml"


def read_by_prometheus() -> set[tuple[str, int]]:
    """Whom its file names, but itself."""
    config = yaml.safe_load(files(COMPOSE["prometheus"])["/etc/prometheus/prometheus.yml"])
    named = set()
    for job in config["scrape_configs"]:
        for group in job.get("static_configs", []):
            named |= {(one.split(":")[0], int(one.split(":")[1])) for one in group["targets"]}
        for asked in job.get("dns_sd_configs", []):
            named |= {(name, asked["port"]) for name in asked["names"]}
    first = {second: name for name, second in COPIES.items()}
    return {
        (f"{SERVICES[first.get(name, name)]}/{first.get(name, name)}", port)
        for name, port in named - {("localhost", 9090)}
    }


@pytest.mark.parametrize("name", SERVICES)
def test_a_service_may_call_exactly_what_its_settings_name(
    name: str, made: Callable[..., Any]
) -> None:
    pod, umbrella = made("Workload", name)["template"]["spec"], SERVICES[name]
    containers = [*pod.get("initContainers", []), *pod["containers"]]
    named = {one for container in containers for one in hosts(container, umbrella)}
    if name == "toxiproxy":  # in its file
        (proxy,) = json.loads(files(COMPOSE[name])["/config/toxiproxy.json"])
        host, port = proxy["upstream"].split(":")
        named.add((f"{umbrella}/{host}", int(port)))
    if name == "prometheus":
        named |= read_by_prometheus()
    if name == "grafana":
        (source,) = yaml.safe_load(files(COMPOSE[name])[SOURCE])["datasources"]
        found = re.fullmatch(r"http://([\w-]+):(\d+)", source["url"])
        assert found
        named.add((f"{umbrella}/{found[1]}", int(found[2])))
    outside = INTERNET if "DISCORD_WEBHOOK_URL" in settings(pod["containers"][0]) else set()
    assert allowed(made("NetworkPolicy", name), umbrella)[1] == named | DNS | outside


def test_whoever_calls_a_service_is_let_in_by_it(
    made: Callable[..., Any], setups: dict[str, Any], rendered: dict[str, list[dict[str, Any]]]
) -> None:
    calls, let_in, open_ports = set(), set(), set()
    for umbrella, everything in rendered.items():
        for one in everything:
            me = f"{umbrella}/{one['metadata']['name']}"
            if one["kind"] == "Service":
                open_ports |= {(me, port["port"]) for port in one["spec"].get("ports", [])}
            if one["kind"] == "NetworkPolicy" and one["metadata"]["name"] != "default-deny":
                into, out = allowed(one["spec"], umbrella)
                let_in |= {(caller, me, port) for caller, port in into}
                calls |= {(me, to, port) for to, port in out - DNS - INTERNET - KUBERNETES}
    # The entrance is k3s's: no chart of ours says whom it calls.
    assert let_in - calls == {(ENTRANCE, *PUBLIC)}
    assert calls <= let_in
    assert {(to, port) for _, to, port in let_in} <= open_ports
    # What only setup calls is what its settings name.
    for name, pod in setups.items():
        me = f"{SERVICES[name]}/{name}-setup"
        assert {(to, port) for caller, to, port in calls if caller == me} == hosts(
            pod["containers"][0], SERVICES[name]
        )
    readers = {"log-ingestor", "detector", "correlator", "platform-api"}
    broken = {
        "shop-storefront": 8100,
        "shop-orders": 8101,
        "shop-payments": 8102,
        "toxiproxy": 8474,
    }
    assert calls == {
        ("platform/platform-api", "platform/chaos-controller", 8120),
        ("platform/chaos-controller", "platform/platform-db", 5432),
        *(("platform/chaos-controller", f"shop/{name}", port) for name, port in broken.items()),
        *((f"platform/{name}", "platform/platform-db", 5432) for name in readers),
        *((f"platform/{name}", "platform/redpanda", 9092) for name in readers),
        ("platform/redpanda-setup", "platform/redpanda", 9092),
        ("platform/redpanda-setup", "platform/redpanda", 9644),
        ("platform/detector", "platform/mlflow", 5000),
        ("platform/platform-api", "platform/mlflow", 5000),
        ("platform/retraining", "platform/platform-db", 5432),
        ("platform/retraining", "platform/mlflow", 5000),
        ("platform/mlflow", "platform/mlflow-db", 5432),
        ("platform/dashboard", "platform/platform-api", 8150),
        ("collector/collector", "platform/redpanda", 9092),
        ("shop/shop-traffic", "shop/shop-storefront", 8100),
        ("shop/shop-storefront", "shop/shop-orders", 8101),
        ("shop/shop-orders", "shop/shop-payments", 8102),
        ("shop/shop-orders", "shop/toxiproxy", 5433),
        ("shop/toxiproxy", "shop/orders-db", 5432),
        ("observability/grafana", "observability/prometheus", 9090),
        ("observability/prometheus", "shop/shop-storefront", 8100),
        ("observability/prometheus", "shop/shop-orders", 8101),
        ("observability/prometheus", "shop/shop-payments", 8102),
        ("observability/prometheus", "platform/log-ingestor", 8110),
        ("observability/prometheus", "platform/chaos-controller", 8120),
        ("observability/prometheus", "platform/detector", 8130),
        ("observability/prometheus", "platform/correlator", 8140),
        ("observability/prometheus", "platform/platform-api", 8151),
    }


def test_faults_are_only_put_in_by_the_chaos_controller(made: Callable[..., Any]) -> None:
    into, _ = allowed(made("NetworkPolicy", "toxiproxy"), "shop")
    assert {caller for caller, port in into if port == 8474} == {"platform/chaos-controller"}


# ---------------------------------------------------------------- who may talk to Kubernetes
def test_only_the_chaos_controller_has_a_login_to_kubernetes(
    rendered: dict[str, list[dict[str, Any]]], made: Callable[..., Any]
) -> None:
    accounts = [
        one
        for everything in rendered.values()
        for one in everything
        if one["kind"] == "ServiceAccount"
    ]
    assert {one["metadata"]["name"] for one in accounts} == KNOWN_TO_KUBERNETES
    assert all(one["automountServiceAccountToken"] is False for one in accounts)
    pod = made("Workload", "chaos-controller")["template"]["spec"]
    assert pod["serviceAccountName"] == "chaos-controller"
    (login,) = [one for one in pod["volumes"] if "projected" in one]
    token, ca = login["projected"]["sources"]
    assert token["serviceAccountToken"]["path"] == "token"
    assert ca["configMap"]["items"] == [{"key": "ca.crt", "path": "ca.crt"}]
    (container,), (migration,) = pod["containers"], pod["initContainers"]
    (mount,) = [one for one in container["volumeMounts"] if one["name"] == login["name"]]
    assert mount["readOnly"] is True
    assert mount["mountPath"] == LOGIN.as_posix()
    assert login["name"] not in {one["name"] for one in migration["volumeMounts"]}
    (block,) = [
        peer["ipBlock"]
        for rule in made("NetworkPolicy", "chaos-controller")["egress"]
        for peer in rule["to"]
        if "ipBlock" in peer
    ]
    assert block == {"cidr": "0.0.0.0/0"}


def test_it_may_only_list_and_delete_the_shops_pods(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    """What that means is tried in services/chaos-controller/tests/test_kubernetes.py."""
    (role,), (binding,) = (
        [one for everything in rendered.values() for one in everything if one["kind"] == kind]
        for kind in ("Role", "RoleBinding")
    )
    assert (
        role["metadata"] == binding["metadata"] == {"name": "chaos-controller", "namespace": "shop"}
    )
    assert role["rules"] == [
        {"apiGroups": [""], "resources": ["pods"], "verbs": ["list", "delete"]}
    ]
    assert (binding["roleRef"]["kind"], binding["roleRef"]["name"]) == ("Role", "chaos-controller")
    account = {"kind": "ServiceAccount", "name": "chaos-controller", "namespace": "platform"}
    assert binding["subjects"] == [account]


def test_the_controller_finds_the_services_by_the_charts_labels(made: Callable[..., Any]) -> None:
    for name in SHOP_SERVICES:
        labels = made("Workload", name)["template"]["metadata"]["labels"]
        assert labels["app.kubernetes.io/name"] == name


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


# ---------------------------------------------------------------- the Collector (ADR 0091)
@pytest.fixture(scope="session")
def collector(rendered: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    (one,) = [one for one in rendered["collector"] if one["kind"] == "DaemonSet"]
    spec: dict[str, Any] = one["spec"]
    return spec


def test_the_collector_is_that_of_compose_with_settings_for_kubernetes(
    collector: dict[str, Any], rendered: dict[str, list[dict[str, Any]]]
) -> None:
    (container,) = collector["template"]["spec"]["containers"]
    compose = COMPOSE["otel-collector"]
    assert container["image"] == compose["image"]
    same_memory(container, compose)
    (config,) = [one["data"] for one in rendered["collector"] if one["kind"] == "ConfigMap"]
    ((path, text),) = files(compose).items()
    assert config == {"config.yaml": text}
    (mount,) = [one for one in container["volumeMounts"] if one["name"] == "files"]
    assert (mount["mountPath"], mount["subPath"]) == (path, "config.yaml")
    # Each of its settings is used, since a wrong name would change nothing and say nothing.
    assert set(settings(container)) <= set(re.findall(r"\$\{env:(\w+)", text))
    assert hosts(container, "platform") == {("platform/redpanda", 9092)}
    # On a new machine the shop may write before the Collector is there.
    assert settings(container)["START_AT"] == "beginning"
    assert settings(container)["IN_KUBERNETES"] == "true"


def test_the_collector_reads_whom_it_reads_in_compose(collector: dict[str, Any]) -> None:
    (container,) = collector["template"]["spec"]["containers"]
    found = re.fullmatch(
        r"/var/log/pods/shop_\*/\{([\w,-]+)\}/\*\.log", settings(container)["LOG_FILES"]
    )
    assert found
    labelled = {name for name, one in COMPOSE.items() if "logging" in one}
    assert set(found[1].split(",")) == labelled
    assert labelled <= {name for name, umbrella in SERVICES.items() if umbrella == "shop"}


def test_the_collector_may_read_the_log_files_and_little_else(collector: dict[str, Any]) -> None:
    """Its namespace allows everything, so nothing but this test holds it."""
    pod = collector["template"]["spec"]
    assert set(pod) == {
        "automountServiceAccountToken",
        "containers",
        "enableServiceLinks",
        "securityContext",
        "volumes",
    }  # nothing of the machine's network or processes
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"] == {
        "runAsUser": 0,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    (container,) = pod["containers"]
    assert container["securityContext"] == {
        "readOnlyRootFilesystem": True,
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
    }
    machine = {one["name"]: one["hostPath"]["path"] for one in pod["volumes"] if "hostPath" in one}
    assert machine == {"logs": "/var/log/pods", "state": "/var/lib/log-anomaly-collector"}
    where = {one["name"]: one["mountPath"] for one in container["volumeMounts"]}
    assert where["logs"] == machine["logs"]
    config = yaml.safe_load(files(COMPOSE["otel-collector"])["/etc/otelcol-contrib/config.yaml"])
    assert where["state"] == config["extensions"]["file_storage"]["directory"]
    assert set(writable(container).values()) == {"tmp", "state"}


def test_two_collectors_never_share_a_machine(collector: dict[str, Any]) -> None:
    assert collector["updateStrategy"] == {
        "type": "RollingUpdate",
        "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1},
    }


# ---------------------------------------------------------------- the way in from the internet
def ways_in(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Whatever would let somebody in from outside the cluster."""
    return [
        one
        for one in documents
        if one["kind"] in {"Ingress", "IngressRoute", "Gateway", "HTTPRoute"}
        or (one["kind"] == "Service" and one["spec"].get("type", "ClusterIP") != "ClusterIP")
    ]


def test_nothing_is_on_the_internet_without_a_name(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    assert [one for documents in rendered.values() for one in ways_in(documents)] == []


def test_with_a_name_only_the_dashboard_is(charts: Path, made: Callable[..., Any]) -> None:
    host = "logs.example.org"
    named = ("--set", f"global.host={host}")
    (way_in,) = [one for name in RELEASES for one in ways_in(render(charts, name, more=named))]
    about, spec = way_in["metadata"], way_in["spec"]

    assert way_in["kind"] == "Ingress"
    assert spec["ingressClassName"] == "traefik"
    (rule,) = spec["rules"]  # for its name only: by the bare address there is nothing
    (path,) = rule["http"]["paths"]
    assert (rule["host"], path["path"], path["pathType"]) == (host, "/", "Prefix")
    # The dashboard, by the name of its port.
    to = path["backend"]["service"]
    assert (f"{about['namespace']}/{to['name']}", 8080) == PUBLIC
    assert to["port"]["name"] in {port["name"] for port in made("Service", to["name"])["ports"]}
    # By HTTPS only, with a certificate from the one that the entrance knows by this name.
    assert spec["tls"] == [{"hosts": [host]}]
    # (What the entrance itself is told: test_charts_on_kubernetes.py.)
    entrance = yaml.safe_load((ROOT / "deploy/k8s/entrance.yaml").read_text(encoding="utf-8"))
    (known,) = yaml.safe_load(entrance["spec"]["valuesContent"])["certificatesResolvers"]
    router = "traefik.ingress.kubernetes.io/router"
    assert about["annotations"] == {
        f"{router}.entrypoints": "websecure",
        f"{router}.tls.certresolver": known,
    }


# ---------------------------------------------------------------- the backups (ADR 0102)
@pytest.fixture(scope="session")
def on_a_server(charts: Path) -> list[dict[str, Any]]:
    return [one for umbrella in ("shop", "platform") for one in render(charts, umbrella, "prod")]


@pytest.fixture(scope="session")
def nightly(on_a_server: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """By the database that is copied."""
    return {
        name.removesuffix("-backup"): one
        for one in on_a_server
        if one["kind"] == "CronJob" and (name := one["metadata"]["name"]).endswith("-backup")
    }


def test_each_database_is_copied_every_night(nightly: dict[str, dict[str, Any]]) -> None:
    """But MLflow's: without its files it is of no use, and `task server:models` has both."""
    assert set(nightly) == set(POSTGRES) - {"mlflow-db"} == set(server.DATABASES)
    for name, job in nightly.items():
        assert job["metadata"]["namespace"] == server.DATABASES[name][0] == SERVICES[name]
        spec = job["spec"]
        assert re.fullmatch(r"\d+ \d+ \* \* \*", spec["schedule"])
        assert spec["timeZone"] == "Etc/UTC"
        assert spec["concurrencyPolicy"] == "Forbid"
        # Without it, a machine that is off at that minute has no copy of that day.
        assert spec["startingDeadlineSeconds"] >= 6 * 3600
        assert not spec.get("suspend")


def test_the_laptop_sends_nothing_anywhere(rendered: dict[str, list[dict[str, Any]]]) -> None:
    everything = [one for release in RELEASES for one in rendered[release]]
    assert "backup" not in json.dumps(everything)


def test_whoever_sends_the_copy_has_no_password(
    nightly: dict[str, dict[str, Any]], made: Callable[..., Any]
) -> None:
    for name, job in nightly.items():
        umbrella, database = server.DATABASES[name]
        pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        strict(pod)
        (dump,), (send,) = pod["initContainers"], pod["containers"]
        (postgres,) = made("StatefulSet", name)["template"]["spec"]["containers"]
        # An older pg_dump refuses a newer server.
        assert dump["image"] == postgres["image"]
        theirs = settings(postgres)
        assert settings(dump) == {
            "PGHOST": name,
            "PGUSER": theirs["POSTGRES_USER"],
            "PGDATABASE": theirs["POSTGRES_DB"],
            "PGPASSWORD": theirs["POSTGRES_PASSWORD"],
            "PGCONNECT_TIMEOUT": "10",
        }
        assert database == theirs["POSTGRES_DB"] == theirs["POSTGRES_USER"]
        assert "backup-url" in server.SECRETS[umbrella]
        address = {"name": umbrella, "key": "backup-url", "optional": False}
        assert [one["valueFrom"]["secretKeyRef"] for one in send["env"] if "valueFrom" in one] == [
            address
        ]
        # Between the two, and only the first one may write.
        assert writable(dump)["/copy"] == "copy"
        assert "/copy" not in writable(send)
        # Not in memory: it grows with the database.
        (between,) = [one["emptyDir"] for one in pod["volumes"] if one["name"] == "copy"]
        assert "medium" not in between


def test_a_copy_may_go_out_and_nothing_may_come_in(on_a_server: list[dict[str, Any]]) -> None:
    policies = {
        one["metadata"]["name"]: one["spec"]
        for one in on_a_server
        if one["kind"] == "NetworkPolicy"
    }
    for name, (umbrella, _) in server.DATABASES.items():
        me = f"{umbrella}/{name}-backup"
        into, out = allowed(policies[f"{name}-backup"], umbrella)
        assert into == set()
        assert out == DNS | INTERNET | {(f"{umbrella}/{name}", 5432)}
        assert (me, 5432) in allowed(policies[name], umbrella)[0]
        # The database itself still calls nobody.
        assert allowed(policies[name], umbrella)[1] == DNS


# ---------------------------------------------------------------- the retraining, by the clock
@pytest.fixture(scope="session")
def timed(rendered: dict[str, list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    """The jobs of the models (ADR 0107, 0108), by their names."""
    return {
        name.removeprefix("retraining-"): one["spec"]
        for one in rendered["platform"]
        if one["kind"] == "CronJob" and (name := one["metadata"]["name"])
    }


def test_new_models_are_made_each_week_or_when_asked_and_decided_about_each_hour(
    timed: dict[str, dict[str, Any]],
) -> None:
    assert set(timed) == {"retrain", "asked", "promote"}
    assert re.fullmatch(r"\d+ \d+ \* \* [0-6]", timed["retrain"]["schedule"])
    assert re.fullmatch(r"\d+ \* \* \* \*", timed["promote"]["schedule"])
    # The Models page says so, in these words.
    assert timed["asked"]["schedule"] == "*/5 * * * *"
    page = (ROOT / "dashboard/src/pages/models-retraining.tsx").read_text(encoding="utf-8")
    assert "a job looks for requests every five minutes" in page
    for spec in timed.values():
        assert spec["timeZone"] == "Etc/UTC"
        assert spec["concurrencyPolicy"] == "Forbid"
        assert not spec.get("suspend")
    # Without it, a machine that is off at that minute learns nothing for another week.
    assert timed["retrain"]["startingDeadlineSeconds"] >= 6 * 3600


def test_what_runs_by_the_clock_is_the_image_of_compose_with_its_settings(
    timed: dict[str, dict[str, Any]],
) -> None:
    does = {"retrain": "retrain", "asked": "retrain", "promote": "promote"}
    for name, spec in timed.items():
        what = does[name]
        job = spec["jobTemplate"]["spec"]
        pod = job["template"]["spec"]
        strict(pod)
        (container,) = pod["containers"]
        compose = COMPOSE["retraining"]
        assert container["image"] == compose["image"]
        same_settings(container, compose, "platform")
        same_memory(container, compose)
        assert writable(container) == {"/tmp": "tmp"}  # noqa: S108
        # logad knows these words, and finds and writes its files where it can.
        program, *words = container["args"]
        given = cli._build_parser().parse_args(words)
        assert (program, given.command, given.dry_run) == ("logad", what, False)
        text = (ROOT / "ml/Dockerfile").read_text(encoding="utf-8")
        (home,) = re.findall(r"^WORKDIR (/app)$", text, flags=re.M)
        assert f"COPY ml/params.yaml {home}/{given.params}\n" in text
        if what == "retrain":
            assert given.work_dir.as_posix().startswith("/tmp/")  # noqa: S108
            # The run's history says who asked for it, and only one of them looks for a request.
            assert given.by == {"retrain": "schedule", "asked": "admin"}[name]
            # From then on the API says of a run still at work that it was cut off.
            assert timedelta(seconds=job["activeDeadlineSeconds"]) == LONGEST
        # It is let through the network's rules some seconds late, and may find the other at work.
        assert given.wait >= 60
        assert job["activeDeadlineSeconds"] > given.wait + LONGEST_RUN_S
        # Each try is a pod of its own, so what a failed one said can still be read.
        assert pod["restartPolicy"] == "Never"


def test_a_request_is_tried_once_and_the_week_is_tried_again(
    timed: dict[str, dict[str, Any]],
) -> None:
    # A run that failed has answered the request, so another try would find none.
    assert timed["asked"]["jobTemplate"]["spec"]["backoffLimit"] == 0
    assert timed["retrain"]["jobTemplate"]["spec"]["backoffLimit"] > 0


def test_what_runs_by_the_clock_calls_whom_its_settings_name(
    timed: dict[str, dict[str, Any]], rendered: dict[str, list[dict[str, Any]]]
) -> None:
    (policy,) = [
        one["spec"]
        for one in rendered["platform"]
        if (one["kind"], one["metadata"]["name"]) == ("NetworkPolicy", "retraining")
    ]
    into, out = allowed(policy, "platform")
    assert into == set()
    for spec in timed.values():
        template = spec["jobTemplate"]["spec"]["template"]
        (container,) = template["spec"]["containers"]
        assert out == hosts(container, "platform") | DNS
        chosen = policy["podSelector"]["matchLabels"]
        assert chosen.items() <= template["metadata"]["labels"].items()


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["--set", "retraining.port=80"], "retraining: no such setting: port"),
        (["--set", "retraining.jobs.retrain.late=null"], "retraining: the job retrain needs late"),
    ],
)
def test_a_mistake_in_a_timetable_stops_helm(charts: Path, args: list[str], why: str) -> None:
    folder = charts / "platform"
    done = helm("template", "x", str(folder), "--values", str(folder / "values-local.yaml"), *args)
    assert done.returncode != 0
    assert why in done.stderr


# ---------------------------------------------------------------- what Helm refuses
@pytest.mark.parametrize(
    ("args", "why"),
    [
        ([], r"global\.images\.shop-\w+: which image to run"),
        (["--set", "shop-orders.probe.live=/"], "shop-orders: no such setting: probe"),
        (
            ["--set", "shop-orders.single=true,shop-orders.scale.max=2"],
            "shop-orders: with single or volume there is one copy, and scale wants more",
        ),
        (
            ["--set", "orders-db.scale.max=2"],
            "orders-db: with single or volume there is one copy, and scale wants more",
        ),
        (["--set", "orders-db.user=null"], "orders-db: volume needs user, who owns the files"),
        (
            ["--set-json", 'toxiproxy.files={"/config/more.json": "files/more.json"}'],
            "toxiproxy: no such file in the chart: files/more.json",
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
    images = {name: f"ghcr.io/x/y/{name}:{'a' * 40}@sha256:{'b' * 64}" for name in OURS}
    (tmp_path / "images.yaml").write_text(yaml.safe_dump({"global": {"images": images}}))
    used = set()
    for umbrella in UMBRELLAS:
        done = helm("template", str(charts / umbrella), "--values", str(tmp_path / "images.yaml"))
        assert done.returncode == 0, done.stderr
        used |= set(re.findall(r'image: "(.*)"', done.stdout))
    others = {COMPOSE[name]["image"] for name in SERVICES if name not in OURS}
    assert used == set(images.values()) | others
