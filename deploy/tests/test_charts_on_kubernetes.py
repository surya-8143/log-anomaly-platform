"""The charts (deploy/helm), as a real Kubernetes API reads them: k3s, without the part that
runs pods. It is asked to say what it would do (a dry run), so nothing is made. It knows every
field and its type, and what a namespace of ours lets a pod do: more than a list of schemas.

It also has the chart of Traefik, the entrance from the internet, with k3s's settings for it.
Those of Argo CD, Kyverno and Sealed Secrets are fetched from the internet, as k3s would do.
"""

import base64
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import k8s
import pytest
import server
import yaml
from testcontainers.core.container import DockerContainer

from deploy_testing import ROOT, ok, run

HELM = ROOT / "deploy/helm"
RELEASES = ("collector", "observability", "platform", "shop")  # and their namespaces
# Each is rendered as on the laptop, and once more with each other file of settings on top.
MORE_SETTINGS = [
    (path.parent.name, name)
    for path in sorted(HELM.glob("*/values-*.yaml"))
    if (name := path.stem.removeprefix("values-")) != "local"
]
RENDERED = [*((release, None) for release in RELEASES), *MORE_SETTINGS]
# Only the dashboard has a name on the internet; without one, its Ingress is not made (ADR 0098).
NAMED = "--set=global.host=logs.example.org"

Kubectl = Callable[[str, Any], tuple[int, str]]
Helm = Callable[..., list[dict[str, Any]]]


def kubernetes() -> str:
    """The image of the cluster on the laptop, so both are the same version."""
    found = re.search(r'^KUBERNETES = "(.+)"$', (ROOT / "scripts/k8s.py").read_text(), re.M)
    assert found
    return found[1]


@pytest.fixture(scope="module")
def k3s(docker: None) -> Iterator[DockerContainer]:
    container = (
        DockerContainer(kubernetes())
        .with_command(
            "server --disable-agent --disable=metrics-server,servicelb,local-storage,coredns"
        )
        .with_tmpfs_mount("/run")
        .with_tmpfs_mount("/var/run")
    )
    with container:
        until = time.monotonic() + 90
        while run(container, "kubectl get --raw /readyz")[0] != 0:
            assert time.monotonic() < until, "k3s does not answer"
            time.sleep(0.5)
        yield container


@pytest.fixture(scope="module")
def kubectl(k3s: DockerContainer) -> Kubectl:
    """Runs a command with documents as its input: how it ended, and what it said."""

    def ask(command: str, documents: Any) -> tuple[int, str]:
        k3s.copy_into_container(yaml.safe_dump_all(documents).encode(), "/documents.yaml")
        return run(k3s, f"kubectl {command} --filename /documents.yaml 2>&1")

    namespaces = (ROOT / "deploy/k8s/namespaces.yaml").read_text(encoding="utf-8")
    code, told = ask("apply", yaml.safe_load_all(namespaces))
    assert code == 0, told
    # Kubernetes gives each namespace an account, a moment later; pods need it.
    for name in RELEASES:
        wait_for(k3s, f"--namespace {name} get serviceaccount default")
    return ask


def wait_for(k3s: DockerContainer, what: str) -> str:
    """What `kubectl` says, once there is something to say."""
    until = time.monotonic() + 30
    while (told := run(k3s, f"kubectl {what} 2>&1"))[0] != 0:
        assert time.monotonic() < until, told[1]
        time.sleep(0.2)
    return told[1]


@pytest.fixture(scope="module")
def helm() -> Helm:
    """Runs a command: the documents that it writes."""
    program = shutil.which("helm")
    assert program, "this test needs helm (https://helm.sh)"

    def documents(*args: str) -> list[dict[str, Any]]:
        done = subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
            [program, *args], capture_output=True, encoding="utf-8", check=False
        )
        assert done.returncode == 0, done.stderr
        # Ten times as fast as safe_load_all, for the 6 MB of Kyverno.
        return [one for one in yaml.load_all(done.stdout, Loader=yaml.CSafeLoader) if one]

    return documents


@pytest.fixture(scope="module")
def rendered(helm: Helm, tmp_path_factory: pytest.TempPathFactory) -> Helm:
    charts = tmp_path_factory.mktemp("charts") / "helm"
    shutil.copytree(HELM, charts, ignore=shutil.ignore_patterns("*.tgz"))
    for release in RELEASES:
        subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
            [str(shutil.which("helm")), "dependency", "build", str(charts / release)],
            capture_output=True, check=True,
        )  # fmt: skip

    def documents(release: str, more: str | None) -> list[dict[str, Any]]:
        files = [charts / release / f"values-{name}.yaml" for name in ("local", more) if name]
        values = [word for file in files if file.exists() for word in ("--values", str(file))]
        return helm(
            "template", release, str(charts / release), "--namespace", release, *values, NAMED
        )

    return documents


def pods(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the workloads would start, each as a pod of its own."""
    made = []
    for one in documents:
        template = one.get("spec", {}).get("template")
        if template:
            labels = template.get("metadata", {}).get("labels", {})
            about = {**one["metadata"], "labels": labels}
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


# ---------------------------------------------------------------- the entrance (ADR 0098)
ENTRANCE = yaml.safe_load((ROOT / "deploy/k8s/entrance.yaml").read_text(encoding="utf-8"))
CHARTS = "/var/lib/rancher/k3s/server/static/charts"


@pytest.fixture(scope="module")
def entrance(k3s: DockerContainer, helm: Helm, tmp_path_factory: pytest.TempPathFactory) -> Any:
    """What k3s makes of Traefik with our settings: its own chart, its own settings, then ours,
    found by the name that ours are for."""
    where, name = ENTRANCE["metadata"]["namespace"], ENTRANCE["metadata"]["name"]
    theirs = yaml.safe_load(wait_for(k3s, f"-n {where} get helmchart {name} -o yaml"))["spec"]
    folder = tmp_path_factory.mktemp("entrance")
    packed = ok(k3s, f"base64 {CHARTS}/{theirs['chart'].rsplit('/', 1)[1]}")
    (folder / "chart.tgz").write_bytes(base64.b64decode(packed))
    words = []
    for number, spec in enumerate((theirs, ENTRANCE["spec"])):
        file = folder / f"{number}.yaml"
        file.write_text(spec["valuesContent"], encoding="utf-8")
        words += ["--values", str(file)]
    return helm("template", name, str(folder / "chart.tgz"), "--namespace", where, *words)


def test_kubernetes_takes_the_entrance(kubectl: Kubectl, entrance: Any) -> None:
    for documents in ([ENTRANCE], entrance):
        code, told = kubectl(f"apply {ONLY_ASK}", documents)
        assert code == 0, told


def test_the_entrance_is_told_what_we_wanted(entrance: Any) -> None:
    """Its chart takes a misspelt setting, or an empty one, without a word, and leaves it out."""
    made = {one["kind"]: one["spec"] for one in entrance if "spec" in one}
    pod = made["Deployment"]["template"]["spec"]
    (container,) = pod["containers"]
    told = dict(word.removeprefix("--").lower().partition("=")[::2] for word in container["args"])
    http, https = "entrypoints.web.http.redirections.entrypoint", "entrypoints.websecure"
    letsencrypt = "certificatesresolvers.letsencrypt.acme"

    # Nobody stays on HTTP.
    assert (told[f"{http}.to"], told[f"{http}.scheme"]) == (":443", "https")
    assert told[f"{https}.http.tls"] == "true"
    # It gets a certificate, by a proof on port 443, and keeps it on a disk that outlives the
    # pod: Let's Encrypt gives five a week for a name. Two pods at once would both write it.
    assert {name for name in told if name.startswith("certificatesresolvers")} == {
        f"{letsencrypt}.tlschallenge",
        f"{letsencrypt}.storage",
    }
    assert told[f"{letsencrypt}.tlschallenge"] == "true"
    disks = {one["name"]: one["persistentVolumeClaim"]["claimName"]
             for one in pod["volumes"] if "persistentVolumeClaim" in one}  # fmt: skip
    kept = {one["mountPath"] for one in container["volumeMounts"] if one["name"] in disks}
    assert told[f"{letsencrypt}.storage"].rpartition("/")[0] in kept
    assert made["Deployment"]["strategy"]["type"] == "Recreate"
    # A visitor's own address reaches it. Otherwise all of them seem to be one, with one limit
    # for signing in (ADR 0058).
    assert made["Service"]["externalTrafficPolicy"] == "Local"
    assert {port["port"] for port in made["Service"]["ports"]} == {80, 443}
    # It reads who is public from an Ingress and from nothing else, has no page of its own, and
    # does not note who visits, or what they search for.
    assert {name.split(".")[1] for name in told if name.startswith("providers.")} == {
        "kubernetesingress"
    }
    assert told["api.dashboard"] == "false"
    assert "accesslog" not in told
    assert container["resources"]["limits"]["memory"] == "256Mi"


# ---------------------------------------------------------------- Argo CD (ADR 0099)
CLUSTER = [
    one
    for file in sorted((ROOT / "deploy/k8s").glob("*.yaml"))
    for one in yaml.safe_load_all(file.read_text(encoding="utf-8"))
]


FETCHED = [one["metadata"]["name"] for one in CLUSTER if one["kind"] == "HelmChart"]


@pytest.fixture(scope="module")
def fetched(
    docker: None, helm: Helm, tmp_path_factory: pytest.TempPathFactory
) -> Callable[[str], list[dict[str, Any]]]:
    """What k3s makes of a chart that it fetches, in our version and with our settings. So this
    is no quick test (hence `docker`)."""
    folder = tmp_path_factory.mktemp("fetched")

    def fetch(name: str) -> list[dict[str, Any]]:
        (told,) = [one for one in CLUSTER if one["metadata"]["name"] == name and "spec" in one]
        spec = told["spec"]
        values = folder / f"{name}.yaml"
        values.write_text(spec["valuesContent"], encoding="utf-8")
        return helm(
            "template", name, spec["chart"], "--repo", spec["repo"], "--version", spec["version"],
            "--namespace", spec["targetNamespace"], "--values", str(values), "--include-crds",
        )  # fmt: skip

    with ThreadPoolExecutor() as pool:  # all at once: Argo CD's list of versions takes 25 s
        return dict(zip(FETCHED, pool.map(fetch, FETCHED), strict=True)).__getitem__


@pytest.fixture(scope="module")
def argo_cd(fetched: Callable[..., Any]) -> list[dict[str, Any]]:
    return list(fetched("argocd"))


@pytest.mark.parametrize("name", FETCHED)
def test_its_namespace_lets_it_start(
    kubectl: Kubectl, fetched: Callable[..., Any], name: str
) -> None:
    accounts = [one for one in fetched(name) if one["kind"] == "ServiceAccount"]
    code, told = kubectl(f"--namespace {name} apply", accounts)
    assert code == 0, told

    code, told = kubectl(f"--namespace {name} create {ONLY_ASK}", pods(fetched(name)))

    assert code == 0, told


def test_only_the_parts_of_argo_cd_that_we_use(argo_cd: Any) -> None:
    """Its chart, too, takes a misspelt setting without a word."""
    running = {
        one["metadata"]["name"].removeprefix("argocd-"): one["spec"]["template"]["spec"]
        for one in argo_cd
        if one["kind"] in {"Deployment", "StatefulSet"} and one["spec"].get("replicas", 1) > 0
    }
    assert set(running) == {"application-controller", "repo-server", "server", "redis"}
    for name, pod in running.items():
        for container in pod["containers"]:
            assert "memory" in container["resources"]["limits"], name
    # Its page is for whoever has SSH: nothing leads to it from outside.
    assert {one["kind"] for one in argo_cd} & {"Ingress", "IngressRoute", "Gateway"} == set()
    services = [one["spec"] for one in argo_cd if one["kind"] == "Service"]
    assert {one.get("type", "ClusterIP") for one in services} == {"ClusterIP"}
    (settings,) = [one for one in argo_cd if one["metadata"]["name"] == "argocd-cmd-params-cm"]
    assert settings["data"]["server.insecure"] == "true"


def test_kubernetes_takes_what_argo_cd_is_given(
    k3s: DockerContainer, kubectl: Kubectl, argo_cd: Any, helm: Helm
) -> None:
    """Its own kinds have to be there first, which are in its chart."""
    kinds = [one for one in argo_cd if one["kind"] == "CustomResourceDefinition"]
    code, told = kubectl("apply --server-side", kinds)
    assert code == 0, told
    wait_for(k3s, "get applications.argoproj.io,appprojects.argoproj.io --all-namespaces")
    folder = ROOT / "deploy/argocd"
    root = yaml.safe_load((folder / "root.yaml").read_text(encoding="utf-8"))
    listed = ("--set=commit=0123abc", "--set=images.dashboard=ghcr.io/x/y/dashboard:0123abc")
    made = helm("template", "root", str(folder), "--namespace", "argocd", *listed)

    for documents in ([root], made, CLUSTER):
        code, told = kubectl(f"apply {ONLY_ASK}", documents)
        assert code == 0, told
        assert len(told.splitlines()) == len(documents) > 0, told


# ---------------------------------------------------------------- Sealed Secrets (ADR 0100)
def test_the_server_can_be_asked_for_the_key_that_encrypts(fetched: Callable[..., Any]) -> None:
    """At the address that `task server:seal` uses."""
    found = re.fullmatch(
        r"/api/v1/namespaces/([\w-]+)/services/http:([\w-]+):(\d+)/proxy/v1/cert\.pem",
        server.CERTIFICATE,
    )
    assert found
    services = {
        (one["metadata"]["namespace"], one["metadata"]["name"], str(port["port"]))
        for one in fetched("sealed-secrets")
        if one["kind"] == "Service"
        for port in one["spec"]["ports"]
    }
    assert found.groups() in services


def test_nobody_else_can_ask_it_anything(fetched: Callable[..., Any]) -> None:
    documents = fetched("sealed-secrets")
    services = [one["spec"] for one in documents if one["kind"] == "Service"]
    assert {one.get("type", "ClusterIP") for one in services} == {"ClusterIP"}
    # Its chart would let everybody who can sign in to the cluster through.
    assert [one for one in documents if "proxier" in one["metadata"]["name"]] == []
    (program,) = [
        one["spec"]["template"]["spec"] for one in documents if one["kind"] == "Deployment"
    ]
    (container,) = program["containers"]
    assert container["resources"]["limits"]["memory"] == "128Mi"


@pytest.mark.parametrize("release", sorted(k8s.SECRETS))
def test_kubernetes_takes_an_encrypted_password(
    k3s: DockerContainer, kubectl: Kubectl, fetched: Callable[..., Any], release: str
) -> None:
    """In the form that kubeseal writes."""
    kinds = [one for one in fetched("sealed-secrets") if one["kind"] == "CustomResourceDefinition"]
    code, told = kubectl("apply --server-side", kinds)
    assert code == 0, told
    wait_for(k3s, "get sealedsecrets.bitnami.com --all-namespaces")
    where = {"name": release, "namespace": release}
    sealed = {
        "apiVersion": "bitnami.com/v1alpha1",
        "kind": "SealedSecret",
        "metadata": where,
        "spec": {
            "encryptedData": dict.fromkeys(k8s.SECRETS[release], "AgBMwZJy"),
            "template": {"metadata": where},
        },
    }
    code, told = kubectl(f"apply {ONLY_ASK}", [sealed])
    assert code == 0, told


# ---------------------------------------------------------------- Kyverno (ADR 0101)
def test_only_the_part_of_kyverno_that_checks_images(fetched: Callable[..., Any]) -> None:
    documents = fetched("kyverno")
    (running,) = [one for one in documents if one["kind"] == "Deployment"]
    assert f"deployment/{running['metadata']['name']}" in [part for _, part in server.PARTS]
    (container,) = running["spec"]["template"]["spec"]["containers"]
    assert container["resources"]["limits"]["memory"] == "384Mi"
    # It would ask about every object in the cluster.
    assert "--protectGenerationLabels=false" in container["args"]
    # What the installation itself has to wait for: nothing.
    hooks = [one["metadata"].get("annotations", {}).get("helm.sh/hook", "") for one in documents]
    assert [hook for hook in hooks if "pre-install" in hook] == []


def test_kubernetes_takes_the_policy(
    k3s: DockerContainer, kubectl: Kubectl, fetched: Callable[..., Any]
) -> None:
    """Every field of it exists. What it means, only Kyverno can tell."""
    kinds = [
        one
        for one in fetched("kyverno")
        if one["metadata"]["name"] == "imagevalidatingpolicies.policies.kyverno.io"
    ]
    code, told = kubectl("apply --server-side", kinds)
    assert code == 0, told
    wait_for(k3s, "get imagevalidatingpolicies.policies.kyverno.io")
    (file,) = (ROOT / "deploy/policy").glob("*.yaml")
    code, told = kubectl(f"apply {ONLY_ASK}", [yaml.safe_load(file.read_text(encoding="utf-8"))])
    assert code == 0, told
