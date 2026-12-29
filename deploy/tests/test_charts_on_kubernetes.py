"""The charts (deploy/helm), as a real Kubernetes API reads them: k3s, without the part that
runs pods. It is asked to say what it would do (a dry run), so nothing is made. It knows every
field and its type, and what a namespace of ours lets a pod do: more than a list of schemas.
"""

import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import yaml
from testcontainers.core.container import DockerContainer

from deploy_testing import ROOT, run

HELM = ROOT / "deploy/helm"
RELEASES = ("collector", "observability", "platform", "shop")  # and their namespaces
# Each is rendered as on the laptop, and once more with each other file of settings on top.
MORE_SETTINGS = [
    (path.parent.name, name)
    for path in sorted(HELM.glob("*/values-*.yaml"))
    if (name := path.stem.removeprefix("values-")) != "local"
]
RENDERED = [*((release, None) for release in RELEASES), *MORE_SETTINGS]

Kubectl = Callable[[str, Any], tuple[int, str]]


def kubernetes() -> str:
    """The image of the cluster on the laptop, so both are the same version."""
    found = re.search(r'^KUBERNETES = "(.+)"$', (ROOT / "scripts/k8s.py").read_text(), re.M)
    assert found
    return found[1]


@pytest.fixture(scope="module")
def kubectl(docker: None) -> Iterator[Kubectl]:
    """Runs a command with documents as its input: how it ended, and what it said."""
    container = (
        DockerContainer(kubernetes())
        .with_command(
            "server --disable-agent"
            " --disable=traefik,metrics-server,servicelb,local-storage,coredns"
        )
        .with_tmpfs_mount("/run")
        .with_tmpfs_mount("/var/run")
    )

    def ask(command: str, documents: Any) -> tuple[int, str]:
        sent = yaml.safe_dump_all(documents)
        return run(container, f"kubectl {command} --filename - 2>&1 <<'END'\n{sent}\nEND")

    with container:
        until = time.monotonic() + 90
        while run(container, "kubectl get --raw /readyz")[0] != 0:
            assert time.monotonic() < until, "k3s does not answer"
            time.sleep(0.5)
        namespaces = (ROOT / "deploy/k8s/namespaces.yaml").read_text(encoding="utf-8")
        code, told = ask("apply", yaml.safe_load_all(namespaces))
        assert code == 0, told
        # Kubernetes gives each namespace an account, a moment later; pods need it.
        for name in RELEASES:
            while run(container, f"kubectl --namespace {name} get serviceaccount default")[0] != 0:
                assert time.monotonic() < until, f"{name} has no account"
                time.sleep(0.2)
        yield ask


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> Callable[..., list[dict[str, Any]]]:
    program = shutil.which("helm")
    assert program, "this test needs helm (https://helm.sh)"
    charts = tmp_path_factory.mktemp("charts") / "helm"
    shutil.copytree(HELM, charts, ignore=shutil.ignore_patterns("*.tgz"))

    def helm(*args: str) -> str:
        done = subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
            [program, *args], capture_output=True, encoding="utf-8", check=False
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    for release in RELEASES:
        helm("dependency", "build", str(charts / release))

    def documents(release: str, more: str | None) -> list[dict[str, Any]]:
        files = [charts / release / f"values-{name}.yaml" for name in ("local", more) if name]
        values = [word for file in files if file.exists() for word in ("--values", str(file))]
        told = helm("template", release, str(charts / release), "--namespace", release, *values)
        return [one for one in yaml.safe_load_all(told) if one]

    return documents


def pods(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the workloads would start, each as a pod of its own."""
    made = []
    for one in documents:
        template = one.get("spec", {}).get("template")
        if template:
            about = {**one["metadata"], "labels": template["metadata"]["labels"]}
            disks = [  # a StatefulSet adds these itself
                {"name": disk["metadata"]["name"], "persistentVolumeClaim": {"claimName": "its"}}
                for disk in one["spec"].get("volumeClaimTemplates", [])
            ]
            spec = {**template["spec"], "volumes": [*template["spec"].get("volumes", []), *disks]}
            made.append({"apiVersion": "v1", "kind": "Pod", "metadata": about, "spec": spec})
    return made


ONLY_ASK = "--dry-run=server --validate=strict"


@pytest.mark.parametrize(("release", "more"), RENDERED)
def test_kubernetes_takes_everything_in_a_chart(
    kubectl: Kubectl, rendered: Callable[..., Any], release: str, more: str | None
) -> None:
    documents = rendered(release, more)

    code, told = kubectl(f"--namespace {release} apply {ONLY_ASK}", documents)

    assert code == 0, told
    # A line for each, and nothing else: no warning, such as a version that is about to go.
    assert len(told.splitlines()) == len(documents) > 0, told
    assert all(line.endswith("created (server dry run)") for line in told.splitlines()), told


@pytest.mark.parametrize(("release", "more"), RENDERED)
def test_its_namespace_lets_every_pod_start(
    kubectl: Kubectl, rendered: Callable[..., Any], release: str, more: str | None
) -> None:
    """A workload may ask for too much and still be taken: then its pods are refused, later,
    and nobody is told."""
    documents = rendered(release, more)
    accounts = [one for one in documents if one["kind"] == "ServiceAccount"]
    if accounts:  # a pod of an account that does not exist is refused for that
        code, told = kubectl(f"--namespace {release} apply", accounts)
        assert code == 0, told

    code, told = kubectl(f"--namespace {release} create {ONLY_ASK}", pods(documents))

    assert code == 0, told
    assert len(told.splitlines()) == len(pods(documents)) > 0, told


def without(pod: dict[str, Any], field: str) -> dict[str, Any]:
    first, *others = pod["spec"]["containers"]
    less = {name: value for name, value in first.items() if name != field}
    return {**pod, "spec": {**pod["spec"], "containers": [less, *others]}}


def test_every_chart_is_asked_about() -> None:
    charts = {path.parent.name for path in HELM.glob("*/Chart.yaml")}
    assert charts == {*RELEASES, "library"}
    assert ("platform", "prod") in RENDERED


def test_it_would_notice_a_mistake(kubectl: Kubectl, rendered: Callable[..., Any]) -> None:
    """That the checks above check something."""
    shop = rendered("shop", None)
    workload = next(one for one in shop if one["kind"] == "Deployment")
    misspelt = {**workload, "spec": {**workload["spec"], "replica": 1}}
    a_word = {**workload, "spec": {**workload["spec"], "replicas": "one"}}
    pod = pods([workload])[0]

    for documents, command, why in (
        ([misspelt], "apply", 'unknown field "spec.replica"'),
        ([a_word], "apply", "replicas"),
        ([without(pod, "securityContext")], "create", 'violates PodSecurity "restricted'),
    ):
        code, told = kubectl(f"--namespace shop {command} {ONLY_ASK}", documents)
        assert code != 0
        assert why in told
