"""The command that puts everything on Kubernetes (scripts/k8s.py, ADR 0094): what it would do.
Docker, k3d, Helm and kubectl are played here, except where a chart is rendered."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import k8s
import pytest
import yaml
from k8s import RELEASES, SECRETS
from scan import ROOT, output, short

COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
SETTINGS = {name: f"the-{name}" for keys in SECRETS.values() for name in keys.values()}


@pytest.fixture(scope="module")
def rendered() -> dict[str, list[dict[str, Any]]]:
    """What Helm makes of each chart, with this machine's settings."""
    for release in RELEASES:
        output("helm", "dependency", "build", str(ROOT / "deploy/helm" / release))
    return {
        release: [
            made
            for made in yaml.safe_load_all(output("helm", "template", *k8s.chart(release)))
            if made
        ]
        for release in RELEASES
    }


def containers(made: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for one in made:
        runs = one.get("spec", {}).get("jobTemplate", one)  # one inside another, by the clock
        pod = runs.get("spec", {}).get("template", {}).get("spec", {})
        yield from pod.get("containers", [])
        yield from pod.get("initContainers", [])


class Machine:
    """What was run, what it was sent, and what it answers: the first that fits."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked: list[str] = []
        self.sent: list[str] = []
        self.answers: list[tuple[str, str | Callable[[], str]]] = []
        self.fails = ""
        monkeypatch.setattr(k8s, "run", self.run)
        monkeypatch.setattr(k8s, "output", lambda *command: self.run(*command).stdout)

    def run(self, *command: str, sent: bytes | None = None) -> subprocess.CompletedProcess[str]:
        line = " ".join(command)
        self.asked.append(line)
        self.sent.append((sent or b"").decode())
        if self.fails and self.fails in line:
            return subprocess.CompletedProcess(command, 1, "", "it did not work")
        for part, answer in self.answers:
            if part in line:
                return subprocess.CompletedProcess(
                    command, 0, answer if isinstance(answer, str) else answer(), ""
                )
        return subprocess.CompletedProcess(command, 0, "", "")

    def ran(self, part: str) -> list[str]:
        return [line for line in self.asked if part in line]


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Machine:
    monkeypatch.setattr(k8s, "CONFIG", tmp_path / "k8s/config")
    return Machine(monkeypatch)


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)


# ---------------------------------------------------------------- settings
def test_the_secrets_have_what_the_charts_ask_for(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    for release, made in rendered.items():
        asked = {
            (ref["key"], ref["optional"])
            for container in containers(made)
            for one in container.get("env", [])
            if (ref := one.get("valueFrom", {}).get("secretKeyRef"))
        }
        given = SECRETS.get(release, {})
        assert {key for key, _ in asked} == set(given)
        # What a chart cannot do without, `up` asks for before it begins.
        needed = {given[key] for key, optional in asked if not optional}
        assert not needed & k8s.OPTIONAL


def test_what_is_missing_is_said_before_anything_is_made(
    machine: Machine, settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JWT_SECRET", "")
    monkeypatch.delenv("FAULT_TOKEN")
    with pytest.raises(SystemExit) as told:
        k8s.up()
    assert "not set in .env: FAULT_TOKEN, JWT_SECRET." in str(told.value)
    assert "the-" not in str(told.value)
    assert machine.asked == []


def test_nobody_has_to_be_told_and_nobody_to_sign_in(
    settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "")
    monkeypatch.delenv("API_ADMIN_PASSWORD")
    platform = k8s.secrets()["platform"]
    assert not {"discord-webhook-url", "api-admin-password"} & set(platform)
    assert platform["jwt-secret"] == "the-JWT_SECRET"


def test_a_secret_is_in_no_command(machine: Machine, settings: None) -> None:
    for release, values in k8s.secrets().items():
        k8s.write_secret(release, values)
    assert not [line for line in machine.asked if "the-" in line]
    written = [json.loads(text) for text in machine.sent if text]
    assert [one["metadata"] for one in written] == [
        {"name": release, "namespace": release} for release in SECRETS
    ]
    assert written[0]["stringData"]["fault-token"] == "the-FAULT_TOKEN"
    # Else kubectl adds a second copy, in an annotation, which `describe` shows.
    assert all("--server-side" in line for line in machine.ran(" apply "))


@pytest.mark.parametrize(
    ("before", "after", "changed"), [("", "7", False), ("7", "7", False), ("7", "9", True)]
)
def test_a_changed_secret_is_noticed(
    before: str, after: str, changed: bool, machine: Machine
) -> None:
    versions = iter([before, after])
    machine.answers = [(" get secret ", lambda: next(versions))]
    assert k8s.write_secret("shop", {"fault-token": "x"}) is changed


# ---------------------------------------------------------------- the cluster
def clusters(*serving: int, name: str = k8s.CLUSTER) -> str:
    return json.dumps([{"name": name, "serversRunning": count} for count in serving])


def test_a_new_cluster_is_for_this_machine_only_and_has_no_swap(machine: Machine) -> None:
    machine.answers = [
        ("cluster list", clusters(1, name="somebody-elses")),
        ("kubeconfig get", "server: here"),
    ]
    k8s.start_cluster()
    (made,) = machine.ran("cluster create")
    # Without an address, k3d opens Kubernetes' API to the network.
    assert re.search(r" --api-port 127\.0\.0\.1:\d+ ", made)
    # Another image to download, for a way in that nobody uses.
    assert " --no-lb " in made
    # Otherwise it waits forever for a cluster that does not come.
    assert " --timeout " in made
    # The owner's own kubectl still means the cluster that it meant before.
    assert "--kubeconfig-update-default=false" in made
    assert "--kubeconfig-switch-context=false" in made
    (limits,) = machine.ran("docker update")
    limit = re.fullmatch(rf"docker update --memory (\S+) --memory-swap (\S+) {k8s.NODE}", limits)
    assert limit is not None
    assert limit[1] == limit[2]
    assert k8s.CONFIG.read_text(encoding="utf-8") == "server: here"


@pytest.mark.parametrize(("serving", "started"), [(0, 1), (1, 0)])
def test_a_cluster_that_is_there_is_used(serving: int, started: int, machine: Machine) -> None:
    machine.answers = [("cluster list", clusters(serving))]
    k8s.start_cluster()
    assert not machine.ran("cluster create")
    assert len(machine.ran("cluster start")) == started


def test_it_only_ever_talks_to_its_own_cluster(machine: Machine) -> None:
    k8s.kubectl("get", "pods")
    k8s.install("shop", {})
    assert machine.asked[0].startswith(f"kubectl --kubeconfig {k8s.CONFIG} ")
    assert f" --kubeconfig {k8s.CONFIG} " in machine.asked[1]


def test_the_same_kubernetes_as_in_the_controllers_test() -> None:
    test = ROOT / "services/chaos-controller/tests/test_kubernetes.py"
    assert f'K3S = "{k8s.KUBERNETES}"' in test.read_text(encoding="utf-8")


def test_a_namespace_for_each_release() -> None:
    text = (ROOT / "deploy/k8s/namespaces.yaml").read_text(encoding="utf-8")
    enforced = {
        one["metadata"]["name"]: one["metadata"]["labels"]["pod-security.kubernetes.io/enforce"]
        for one in yaml.safe_load_all(text)
    }
    server = ("argocd", "kyverno", "sealed-secrets")  # empty on the laptop
    expected = dict.fromkeys((*RELEASES, *server), "restricted") | {"collector": "privileged"}
    assert enforced == expected
    charts = {path.parent.name for path in (ROOT / "deploy/helm").glob("*/Chart.yaml")}
    assert set(RELEASES) == charts - {"library"}


# ---------------------------------------------------------------- the images
def test_the_charts_images_are_found(rendered: dict[str, list[dict[str, Any]]]) -> None:
    for release, made in rendered.items():
        assert k8s.images(release) == {one["image"] for one in containers(made)}


@pytest.mark.parametrize(
    ("image", "name"),
    [
        ("postgres:17-alpine", "docker.io/library/postgres:17-alpine"),
        ("grafana/k6:2.4.0", "docker.io/grafana/k6:2.4.0"),
        ("ghcr.io/shopify/toxiproxy:2.13.0", "ghcr.io/shopify/toxiproxy:2.13.0"),
        ("localhost:5000/a:1", "localhost:5000/a:1"),
        ("log-anomaly-platform/detector:1a2b", "docker.io/log-anomaly-platform/detector:1a2b"),
    ],
)
def test_an_images_whole_name(image: str, name: str) -> None:
    assert k8s.whole(image) == name


def test_an_image_is_named_by_what_is_in_it(machine: Machine) -> None:
    def named(**about: Any) -> str:
        said = {"Id": "a", "RootFS": {"Layers": ["1"]}, "Config": {"User": "10001"}} | about
        machine.answers = [("image inspect", json.dumps([said]))]
        return k8s.version("x")

    # Docker gives a new ID to each build, also of the same files.
    assert named() == named(Id="b")
    # Compose builds one for the service and for its migration, and writes down for which.
    assert named() == named(Config={"User": "10001", "Labels": {"service": "orders-migrate"}})
    assert len({named(), named(RootFS={"Layers": ["2"]}), named(Config={"User": "0"})}) == 3


THERE = """REF TYPE DIGEST STATUS SIZE UNPACKED
docker.io/library/postgres:17-alpine application/x sha256:1 complete (5/5) 1.0 MiB/1.0 MiB true
docker.io/grafana/k6:2.4.0 application/x sha256:2 incomplete (3/5) 1.0 MiB/2.0 MiB false
docker.io/prom/prometheus:v3 application/x sha256:3 complete (5/5) 1.0 MiB/1.0 MiB false
docker.io/log-anomaly-platform/detector:same application/x sha256:4 complete (5/5) 1/1 true
"""
WANTED = [
    "grafana/k6:2.4.0",
    "log-anomaly-platform/correlator:local",
    "log-anomaly-platform/detector:local",
    "log-anomaly-platform/platform-api:local",
    "postgres:17-alpine",
    "prom/prometheus:v3",
]


def test_only_what_the_cluster_does_not_have_is_loaded(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.answers = [("images check", THERE), ("{{.Server.Arch}}", "arm64\n")]
    loaded: list[tuple[str, ...]] = []
    pulled: list[str] = []
    monkeypatch.setattr(k8s, "version", lambda image: "same" if "detector" in image else "new")
    monkeypatch.setattr(k8s, "pull", pulled.append)
    monkeypatch.setattr(k8s, "load", lambda some, processor: loaded.append((*some, processor)))
    ours = k8s.load_images(WANTED)
    # One that was cut off half way is there and cannot run. Ours share most of what they are
    # made of, so they go together.
    assert sorted(loaded) == [
        ("grafana/k6:2.4.0", "arm64"),
        (
            "log-anomaly-platform/correlator:local",
            "log-anomaly-platform/platform-api:local",
            "arm64",
        ),
        ("prom/prometheus:v3", "arm64"),
    ]
    assert pulled == ["grafana/k6:2.4.0", "prom/prometheus:v3"]  # if Docker has not got them
    prefix = "docker.io/log-anomaly-platform"
    assert [line.split(" --force ")[1] for line in machine.ran("images tag")] == [
        f"{prefix}/correlator:local {prefix}/correlator:new",
        f"{prefix}/platform-api:local {prefix}/platform-api:new",
    ]
    assert ours == {
        "correlator": "log-anomaly-platform/correlator:new",
        "detector": "log-anomaly-platform/detector:same",
        "platform-api": "log-anomaly-platform/platform-api:new",
    }


def test_the_chosen_images_run(rendered: dict[str, list[dict[str, Any]]]) -> None:
    """The names under which the images are given are those that the charts look for."""
    for release, made in rendered.items():
        ours = {short(one["image"]) for one in containers(made) if k8s.is_ours(one["image"])}
        chosen = [f"--set-string=global.images.{name}=chosen/{name}:1" for name in ours]
        text = output("helm", "template", *k8s.chart(release), *chosen)
        assert k8s.OURS not in "".join(re.findall(r"image: .*", text))


# ---------------------------------------------------------------- what runs in it
@pytest.fixture
def no_tunnel(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def forwarded(namespace: str, service: str, port: int) -> Iterator[str]:
        yield "http://127.0.0.1:1"

    monkeypatch.setattr(k8s, "forwarded", forwarded)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "")  # put back afterwards


def test_a_model_that_mlflow_has_is_left_alone(
    machine: Machine, no_tunnel: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(k8s, "has_champion", lambda mlflow, model: model == "shop_windows")
    assert k8s.give_models() is True
    (given,) = machine.ran("logad")
    assert "register-shop-traces --model-dir" in given
    assert Path(given.split("--model-dir ")[1]) == k8s.MODELS / "shop_traces"
    monkeypatch.setattr(k8s, "has_champion", lambda mlflow, model: True)
    assert k8s.give_models() is False


def test_the_models_are_in_the_repository() -> None:
    assert (k8s.MODELS / "shop_windows/windows.json").is_file()
    assert (k8s.MODELS / "shop_traces/traces.json").is_file()


@pytest.mark.parametrize(
    ("changed", "given", "restarted"),
    [
        ((), False, []),
        ((), True, ["platform deployment/detector"]),
        (("shop",), False, ["shop deployment"]),
        (("platform",), True, ["platform deployment"]),
    ],
)
def test_who_is_restarted(
    changed: tuple[str, ...],
    given: bool,
    restarted: list[str],
    machine: Machine,
    settings: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pod reads its secrets when it starts, and the detector its models."""
    machine.answers = [("cluster list", clusters(1))]
    monkeypatch.setattr(k8s, "write_secret", lambda release, values: release in changed)
    monkeypatch.setattr(k8s, "load_images", lambda wanted: {"detector": "d:1"})
    monkeypatch.setattr(k8s, "give_models", lambda: given)
    k8s.up()
    asked = [
        re.sub(r".* --namespace (\S+) rollout restart (\S+)", r"\1 \2", line)
        for line in machine.ran("rollout restart")
    ]
    assert asked == restarted
    installed = machine.ran("helm upgrade --install")
    assert len(installed) == len(RELEASES)
    assert all("--set-string=global.images.detector=d:1" in line for line in installed)


def test_each_step_comes_after_what_it_needs(
    machine: Machine, settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.answers = [("cluster list", "[]"), ("image inspect", '[{"RootFS": 1, "Config": {}}]')]
    machine.answers.append(("helm template", "image: log-anomaly-platform/detector:local"))
    monkeypatch.setattr(k8s, "load", lambda some, processor: machine.asked.append("load"))
    monkeypatch.setattr(k8s, "give_models", lambda: machine.asked.append("give models"))
    k8s.up()
    steps = [
        "docker compose --profile * build",
        "k3d cluster create",
        "docker update --memory",
        " apply --filename ",
        " apply --server-side ",
        "load",
        "images tag",
        "helm upgrade --install",
        "give models",
        "get deployments,",
    ]
    first = [next(n for n, line in enumerate(machine.asked) if step in line) for step in steps]
    assert first == sorted(first)
    assert str(ROOT / "deploy/k8s/namespaces.yaml") in machine.asked[first[3]]


def test_it_waits_for_whatever_the_charts_start(
    machine: Machine, rendered: dict[str, list[dict[str, Any]]]
) -> None:
    """And not for a run by the clock, which may have failed last night (ADR 0107)."""
    k8s.wait()
    everything = [one for made in rendered.values() for one in made]
    started = [one for one in everything if list(containers([one])) and one["kind"] != "CronJob"]
    for release in RELEASES:
        (asked,) = machine.ran(f"--namespace {release} get ")
        kinds, selector, _ = asked.split(" get ")[1].split()
        assert set(kinds.split(",")) == {f"{one['kind'].lower()}s" for one in started}
        assert selector == "--selector=!timed"
    timed = [one["spec"]["jobTemplate"] for one in everything if one["kind"] == "CronJob"]
    assert timed
    assert all("timed" in one["metadata"]["labels"] for one in timed)
    assert not any("timed" in one["metadata"].get("labels", {}) for one in started)


def test_it_waits_for_everything_and_says_what_is_not_ready(machine: Machine) -> None:
    machine.answers = [
        ("--namespace platform get", "deployment.apps/detector\njob.batch/redpanda-setup-1\n"),
        ("--namespace collector get", "daemonset.apps/collector\n"),
        ("get pods", "the list of pods"),
    ]
    k8s.wait()
    assert len(machine.ran("rollout status")) == 2
    assert machine.ran("wait job.batch/redpanda-setup-1 --for=condition=complete")
    machine.fails = "rollout status deployment.apps/detector"
    with pytest.raises(SystemExit, match="the list of pods"):
        k8s.wait()


# ---------------------------------------------------------------- the pages
def test_the_pages_are_beside_composes(rendered: dict[str, list[dict[str, Any]]]) -> None:
    published = {
        str(port).split(":")[1] for service in COMPOSE.values() for port in service.get("ports", [])
    }
    for _, ours, namespace, service, port in k8s.PAGES:
        assert str(ours) not in published
        assert str(ours - 100) in published
        (address,) = [
            one
            for one in rendered[namespace]
            if (one["kind"], one["metadata"]["name"]) == ("Service", service)
        ]
        assert port in [one["port"] for one in address["spec"]["ports"]]


def test_mlflow_answers_on_another_port_of_this_machine(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    (mlflow,) = [one for one in containers(rendered["platform"]) if one["name"] == "mlflow"]
    (hosts,) = [one for one in mlflow["args"] if one.startswith("--allowed-hosts=")]
    assert "127.0.0.1:*" in hosts.split("=")[1].split(",")


def test_a_cluster_that_does_not_run_has_no_pages(machine: Machine) -> None:
    machine.answers = [("cluster list", clusters(0))]
    with pytest.raises(SystemExit, match="task k8s:up"):
        k8s.open_pages()


def test_stop_keeps_the_data(machine: Machine) -> None:
    k8s.main(["stop"])
    assert machine.asked == [f"k3d cluster stop {k8s.CLUSTER}"]


def test_kubectl_is_given_what_was_typed(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []

    def call(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        asked.append(command[1:])
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(subprocess, "run", call)
    monkeypatch.setattr(k8s, "program", lambda name: name)
    assert k8s.main(["kubectl", "-n", "shop", "get", "pods"]) == 3
    assert asked == [["--kubeconfig", str(k8s.CONFIG), "-n", "shop", "get", "pods"]]


def test_down_deletes_this_cluster_and_the_login(machine: Machine) -> None:
    k8s.CONFIG.parent.mkdir()
    k8s.CONFIG.write_text("x", encoding="utf-8")
    k8s.main(["down"])
    assert machine.asked == [f"k3d cluster delete {k8s.CLUSTER}"]
    assert not k8s.CONFIG.exists()
