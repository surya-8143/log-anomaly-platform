"""What Argo CD is told to install on the server (deploy/argocd, ADR 0099): every chart, as it
was in the commit that the images are from, with those images, and nothing that could delete a
database. That a cluster takes it: test_charts_on_kubernetes.py."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import k8s
import pytest
import release
import server
import yaml

from deploy_testing import HELM, RELEASES, ROOT, helm

ARGO = ROOT / "deploy/argocd"
CLUSTER = ROOT / "deploy/k8s"
GITHUB = f"https://github.com/{release.REPOSITORY}"
HERE = "https://kubernetes.default.svc"
HOST = "logs.example.org"
COMMIT = "c" * 40
OURS = {service: f"{release.REGISTRY}/{service}:{COMMIT}@sha256:{'d' * 64}" for service in (
    "chaos-controller", "correlator", "dashboard", "detector", "log-ingestor", "mlflow",
    "platform-api", "shop-orders", "shop-payments", "shop-storefront",
)}  # fmt: skip
Documents = list[dict[str, Any]]


def documents(text: str) -> Documents:
    return [one for one in yaml.safe_load_all(text) if one]


@pytest.fixture(scope="module")
def listed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The list as release.py writes it (its own tests say so)."""
    file = tmp_path_factory.mktemp("deploy") / release.LIST
    more = {"built": "2026-12-29T14:36:23+00:00", "run": f"{GITHUB}/actions/runs/1"}
    file.write_text(yaml.safe_dump({"commit": COMMIT, "images": OURS, **more}))
    return file


@pytest.fixture(scope="module")
def told(listed: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """What is in the root, by kind and name."""
    done = helm(
        "template", "root", str(ARGO), "--namespace", "argocd",
        "--values", str(listed), "--set", f"host={HOST}",
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    return {(one["kind"], one["metadata"]["name"]): one for one in documents(done.stdout)}


Installed = Callable[[str], Documents]


@pytest.fixture(scope="module")
def installed(told: Any, charts: Path, tmp_path_factory: pytest.TempPathFactory) -> Installed:
    """What Argo CD would install for a release: its chart, with what its Application says."""
    folder = tmp_path_factory.mktemp("installed")

    def render(name: str) -> Documents:
        spec = told["Application", name]["spec"]
        source = spec["source"]["helm"]
        chart = charts / Path(spec["source"]["path"]).name
        files = [chart / file for file in source["valueFiles"]]
        values = folder / f"{name}.yaml"
        values.write_text(yaml.safe_dump(source["valuesObject"]))
        words = [str(one) for one in (*(f for f in files if f.exists()), values)]
        done = helm(
            "template", name, str(chart), "--namespace", spec["destination"]["namespace"],
            *(word for file in words for word in ("--values", file)),
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        return documents(done.stdout)

    return render


# ---------------------------------------------------------------- the root
def test_the_root_reads_what_a_release_publishes() -> None:
    """All of it from one branch: Argo CD takes no settings from another one of the same
    repository."""
    root = yaml.safe_load((ARGO / "root.yaml").read_text(encoding="utf-8"))
    source = root["spec"]["source"]
    assert (source["repoURL"], source["targetRevision"]) == (GITHUB, release.BRANCH)
    assert source["path"] == release.ARGO == ARGO.name
    assert source["helm"]["valueFiles"] == [f"/{release.LIST}"]
    assert root["metadata"]["namespace"] == root["spec"]["destination"]["namespace"] == "argocd"
    assert root["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}


def test_without_a_commit_nothing_is_installed() -> None:
    done = helm("template", "root", str(ARGO))
    assert done.returncode != 0
    assert "commit: which one to install" in done.stderr


def test_what_the_root_makes(told: dict[tuple[str, str], Any]) -> None:
    assert set(told) == {
        ("AppProject", "cluster"),
        ("AppProject", "releases"),
        ("AppProject", "secrets"),
        ("Application", "cluster"),
        ("Application", "secrets"),
        *(("Application", name) for name in RELEASES),
    }
    # What may be done has to be there first.
    waves = {
        key: one["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0")
        for key, one in told.items()
    }
    assert waves == {key: "-1" if key[0] == "AppProject" else "0" for key in told}
    # Argo CD reads them in its own namespace only.
    assert {one["metadata"]["namespace"] for one in told.values()} == {"argocd"}


# ---------------------------------------------------------------- the releases
@pytest.mark.parametrize("name", RELEASES)
def test_a_release_is_its_chart_in_the_listed_commit(told: Any, name: str) -> None:
    spec = told["Application", name]["spec"]
    source = spec["source"]
    # Of the commit that the images are from. With main's, a chart could be ahead of them.
    assert (source["repoURL"], source["targetRevision"]) == (GITHUB, COMMIT)
    assert ROOT / source["path"] == HELM / name
    assert spec["destination"] == {"server": HERE, "namespace": name}
    assert spec["project"] == "releases"
    # Whatever is different is put right, by whomever it was changed.
    assert spec["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}


def test_every_chart_is_installed() -> None:
    assert {path.parent.name for path in HELM.glob("*/Chart.yaml")} == {*RELEASES, "library"}


@pytest.mark.parametrize("name", RELEASES)
def test_our_images_are_the_listed_ones(installed: Installed, name: str) -> None:
    images = set(re.findall(r"image: '?([^'\s]+)", yaml.safe_dump_all(installed(name))))
    ours = {image for image in images if "log-anomaly-platform" in image}
    assert ours <= set(OURS.values())
    assert images  # and the others are the charts' own


def test_all_the_listed_images_are_used(installed: Installed) -> None:
    everything = "".join(yaml.safe_dump_all(installed(name)) for name in RELEASES)
    assert {name for name, image in OURS.items() if image not in everything} == set()


def test_the_dashboard_gets_the_name(installed: Installed) -> None:
    hosts = {
        rule["host"]
        for one in installed("platform")
        if one["kind"] == "Ingress"
        for rule in one["spec"]["rules"]
    }
    assert hosts == {HOST}


def test_it_is_installed_as_on_a_server(installed: Installed) -> None:
    """values-prod.yaml: with a second copy of the API."""
    (scaler,) = [one for one in installed("platform") if one["kind"] == "HorizontalPodAutoscaler"]
    assert scaler["spec"]["minReplicas"] == 2


# ---------------------------------------------------------------- what may happen
def test_a_release_may_make_what_its_chart_has_and_no_more(told: Any, installed: Installed) -> None:
    project = told["AppProject", "releases"]["spec"]
    allowed = {(one["group"], one["kind"]) for one in project["namespaceResourceWhitelist"]}
    made = {
        (one["apiVersion"].rpartition("/")[0], one["kind"], one["metadata"].get("namespace", name))
        for name in RELEASES
        for one in installed(name)
    }
    assert {(group, kind) for group, kind, _ in made} == allowed
    # In its own namespace, or another release's.
    assert {namespace for _, _, namespace in made} <= set(RELEASES)
    places = [(one["server"], one["namespace"]) for one in project["destinations"]]
    assert sorted(places) == [(HERE, name) for name in sorted(RELEASES)]
    # Nothing for the whole cluster: Argo CD allows none that is not named.
    assert "clusterResourceWhitelist" not in project
    assert project["sourceRepos"] == [GITHUB]


def test_what_belongs_to_the_machine(told: Any) -> None:
    spec = told["Application", "cluster"]["spec"]
    project = told["AppProject", "cluster"]["spec"]
    assert spec["project"] == "cluster"
    assert ROOT / spec["source"]["path"] == CLUSTER
    assert (spec["source"]["repoURL"], spec["source"]["targetRevision"]) == (GITHUB, COMMIT)
    assert project["sourceRepos"] == [GITHUB]

    files = [one for file in CLUSTER.glob("*.yaml") for one in documents(file.read_text("utf-8"))]
    kinds = {(one["apiVersion"].rpartition("/")[0], one["kind"]) for one in files}
    allowed = project["clusterResourceWhitelist"] + project["namespaceResourceWhitelist"]
    assert kinds == {(one["group"], one["kind"]) for one in allowed}
    places = {one["metadata"].get("namespace") for one in files if one["kind"] != "Namespace"}
    assert places == {one["namespace"] for one in project["destinations"]} == {"kube-system"}


def test_every_entry_goes_where_its_project_allows(told: Any) -> None:
    """Argo CD refuses the whole entry otherwise, also one that names no namespace."""
    entries = [one for (kind, _), one in told.items() if kind == "Application"]
    for entry in entries:
        spec = entry["spec"]
        project = told["AppProject", spec["project"]]["spec"]
        assert spec["destination"] in project["destinations"], entry["metadata"]["name"]
        assert spec["source"]["repoURL"] in project["sourceRepos"], entry["metadata"]["name"]


def test_no_database_goes_because_a_line_in_git_did(told: Any) -> None:
    # A namespace takes everything in it along.
    automated = told["Application", "cluster"]["spec"]["syncPolicy"]["automated"]
    assert automated == {"prune": False, "selfHeal": True}
    # With a finalizer, an Application that goes takes what it installed along.
    assert [one for one in told.values() if "finalizers" in one["metadata"]] == []


def test_argo_cd_has_the_namespace_that_it_is_installed_in() -> None:
    chart = yaml.safe_load((CLUSTER / "argocd.yaml").read_text("utf-8"))
    names = {
        one["metadata"]["name"]
        for one in documents((CLUSTER / "namespaces.yaml").read_text("utf-8"))
    }
    assert names == {*RELEASES, "argocd", "sealed-secrets"}
    assert chart["spec"]["targetNamespace"] == "argocd"
    assert re.fullmatch(r"\d+\.\d+\.\d+", chart["spec"]["version"])


# ---------------------------------------------------------------- the passwords (ADR 0100)
def test_only_encrypted_passwords_are_given(told: Any) -> None:
    spec = told["Application", "secrets"]["spec"]
    project = told["AppProject", "secrets"]["spec"]
    assert spec["project"] == "secrets"
    assert (spec["source"]["repoURL"], spec["source"]["targetRevision"]) == (GITHUB, COMMIT)
    assert ROOT / spec["source"]["path"] == server.SEALED
    # Without them no pod starts again: a file that is gone takes none along.
    assert spec["syncPolicy"]["automated"] == {"prune": False, "selfHeal": True}
    assert project["sourceRepos"] == [GITHUB]
    kinds = [{"group": "bitnami.com", "kind": "SealedSecret"}]
    assert project["namespaceResourceWhitelist"] == kinds
    assert "clusterResourceWhitelist" not in project
    assert {one["namespace"] for one in project["destinations"]} >= set(k8s.SECRETS)


def test_the_files_have_what_the_pods_ask_for() -> None:
    """Once the owner has written them (`task server:seal`)."""
    files = {file.stem: file for file in server.SEALED.glob("*") if file.name != "README.md"}
    assert set(files) in (set(), set(k8s.SECRETS))
    for name, file in files.items():
        (one,) = documents(file.read_text("utf-8"))
        assert (file.suffix, one["kind"]) == (".yaml", "SealedSecret")
        assert (one["metadata"]["name"], one["metadata"]["namespace"]) == (name, name)
        # An annotation would let another name or namespace open it.
        assert not one["metadata"].get("annotations")
        optional = {key for key, value in k8s.SECRETS[name].items() if value in k8s.OPTIONAL}
        assert set(k8s.SECRETS[name]) - optional <= set(one["spec"]["encryptedData"])
