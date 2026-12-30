"""What a change can affect (scripts/affected.py, ADR 0081), on this repository's own files
and on small ones made for a rule. Its one duty is never to leave out a test that the
change could have failed, so what it leaves out is what these tests look at."""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import affected
import pytest
import yaml
from affected import ROOT, components, plan

import cover

MODELS = "services/detector/src/detector/models.py"


def runs_for(*changed: str) -> set[str]:
    return set(plan(changed).tests)


# ---------------------------------------------------------------- on this repository
def test_it_knows_every_component_the_gates_run() -> None:
    measured = cover.components()
    known = [*measured, *cover.unmeasured(measured)]
    assert set(components()) == {component.folder for component in known}


@pytest.mark.parametrize(
    "path",
    [
        "docs/PLAN.md",
        "docs/adr/0081-x.md",
        "README.md",
        "CLAUDE.md",
        # The whole of release-please's pull request.
        "CHANGELOG.md",
        ".github/release-please-manifest.json",
    ],
)
def test_a_page_runs_no_test_builds_no_image_and_starts_no_stack(path: str) -> None:
    found = plan([path])
    assert (found.tests, found.images, found.e2e, found.ml) == ((), False, False, False)


@pytest.mark.parametrize(
    "path",
    [
        "uv.lock",
        "package-lock.json",
        "pyproject.toml",
        "conftest.py",
        "docker-compose.yml",
        "Taskfile.yml",
        ".github/workflows/ci.yml",
        "services/detector/pyproject.toml",
        "dashboard/package.json",
        "services/a-new-one/src/a_new_one/app.py",
        "new-folder/file.txt",
        "a-new-file",
        "services/log-ingestor/tests/a_helper_that_is_gone.py",
    ],
)
def test_what_it_cannot_place_affects_everything(path: str) -> None:
    found = plan(["docs/PLAN.md", path])
    assert found.tests == components()
    assert (found.images, found.e2e, found.ml) == (True, True, True)
    assert set(found.why.values()) == {path}


@pytest.mark.parametrize(
    ("path", "affected", "spared"),
    [
        # Nothing else uses these. (libs/py-common: its test_parties.py scans services/.)
        ("services/shop-payments/main.go", "services/shop-payments", "services/shop-orders"),
        ("services/platform-api/src/platform_api/app.py", "services/platform-api", "dashboard"),
        # ml's tests ask for a retraining as the API does (ADR 0108).
        ("services/platform-api/src/platform_api/store.py", "ml", "services/detector"),
        ("dashboard/src/pages/models.tsx", "dashboard", "services/platform-api"),
        # The correlator's, platform-api's and ml's tests run the detector's code.
        (MODELS, "services/correlator", "services/log-ingestor"),
        (MODELS, "services/platform-api", "services/shop-orders"),
        (MODELS, "ml", "dashboard"),
        # Through log-ingestor, whose code uses it, to a service that never names it.
        ("libs/log-templates/src/log_templates/parser.py", "services/correlator", "dashboard"),
        # A test helper: those that import it. A test file: its own component.
        ("services/log-ingestor/tests/ingestor_testing.py", "ml", "services/shop-orders"),
        ("services/log-ingestor/tests/test_store.py", "services/log-ingestor", "ml"),
        # Read by path, not imported.
        ("contracts/anomalies.schema.json", "dashboard", "services/shop-orders"),
        ("contracts/parties.json", "services/correlator", "loadtest"),
        ("services/shop-orders/src/shop_orders/app.py", "libs/py-common", "services/detector"),
        ("deploy/redpanda/create-topics.sh", "libs/py-common", "services/detector"),
        ("deploy/mlflow/Dockerfile", "services/detector", "ml"),
        ("loadtest/src/choices.ts", "deploy", "dashboard"),
        ("observability/prometheus/alerts.yml", "deploy", "services/detector"),
        ("deploy/helm/shop/values.yaml", "scripts", "services/detector"),
        ("deploy/k8s/namespaces.yaml", "scripts", "dashboard"),
        ("deploy/policy/images.yaml", "scripts", "dashboard"),
        ("deploy/policy/images.yaml", "deploy", "ml"),
        ("dashboard/nginx.conf", "deploy", "ml"),
        ("dashboard/Dockerfile", "deploy", "ml"),
        ("scripts/k8s.py", "deploy", "dashboard"),
        ("services/shop-orders/src/shop_orders/telemetry.py", "deploy", "services/detector"),
    ],
)
def test_who_is_affected(path: str, affected: str, spared: str) -> None:
    assert (ROOT / path).exists()
    assert affected in runs_for(path)
    assert spared not in runs_for(path)


def test_a_file_affects_its_own_component_at_least() -> None:
    for path in affected.tracked():
        if (folder := affected.owner(path)) in components():
            assert folder in runs_for(path), path


def test_several_files_affect_what_each_does() -> None:
    paths = ("services/shop-payments/main.go", "dashboard/src/pages/models.tsx")
    assert runs_for(*paths) == runs_for(paths[0]) | runs_for(paths[1])


@pytest.mark.parametrize(
    ("path", "images", "e2e"),
    [
        ("services/detector/src/detector/detect.py", True, True),
        ("services/detector/Dockerfile", True, True),
        ("dashboard/nginx.conf", True, True),
        ("contracts/ts/anomalies.ts", True, False),  # the dashboard's image is built with it
        ("scripts/scan.py", True, False),  # it looks at the images
        ("scripts/cover.py", False, False),
        ("deploy/otel-collector/config.yaml", True, True),
        ("deploy/helm/shop/values.yaml", False, False),  # Compose does not read the charts
        ("deploy/k8s/namespaces.yaml", False, False),
        ("deploy/policy/images.yaml", False, False),
        ("deploy/argocd/values.yaml", False, False),
        ("deploy/sealed/README.md", False, False),
        ("deploy/terraform/oci/machine.tf", False, False),
        ("observability/grafana/dashboards/shop.json", False, False),  # not in either
        ("e2e/tests/chaos-run.spec.ts", False, True),
        ("deploy/tests/stack_testing.py", False, True),
        ("services/detector/tests/test_detect.py", False, False),
        ("dashboard/src/pages/models.test.tsx", False, False),
        ("ml/src/logad/retrain.py", True, False),  # in the retraining's image
        ("ml/tests/test_gate.py", False, False),
        ("ml/dvc.yaml", False, False),
    ],
)
def test_images_and_the_end_to_end_tests_follow_what_runs(
    path: str, images: bool, e2e: bool
) -> None:
    found = plan([path])
    assert (found.images, found.e2e) == (images, e2e)


def test_the_images_follow_every_file_that_the_retrainings_is_made_of() -> None:
    """Its folder holds much more: the research, which no image has."""
    text = (ROOT / "ml/Dockerfile").read_text(encoding="utf-8")
    copied = [
        path
        for line in re.findall(r"^COPY (?!--from)(.+) \S+$", text, flags=re.M)
        for path in line.split()
    ]
    assert {"uv.lock", "ml/src", "ml/params.yaml"} <= set(copied)
    copied.remove("ml/README.md")  # only has to be there, or uv does not build the package
    for path in (*copied, "ml/Dockerfile"):
        inside = path if (ROOT / path).is_file() else f"{path}/pyproject.toml"
        assert plan([inside]).images, path


def test_the_end_to_end_tests_follow_every_file_their_stack_reads() -> None:
    """Such as the detector's models, which are in a folder of its tests."""
    files = [ROOT / "docker-compose.yml", ROOT / "deploy/e2e/compose.yml"]
    text = "\n".join(file.read_text(encoding="utf-8") for file in files)
    mounted = set(re.findall(r"^ +- \./([^:]+):/", text, re.M))
    # Prometheus and Grafana are not started there.
    read = {folder for folder in mounted if not folder.startswith("observability/")}
    assert {"deploy/redpanda", "services/detector/tests/fixtures/deployed"} <= read

    for path in affected.tracked():
        if path.startswith(tuple(read)) and not path.endswith(".test.ts"):
            assert plan([path]).e2e, path


def test_terraform_runs_for_its_own_files() -> None:
    assert plan(["deploy/terraform/oci/tests/free_and_closed.tftest.hcl"]).terraform
    assert plan([".github/workflows/terraform.yml"]).terraform
    assert not plan(["deploy/helm/shop/values.yaml"]).terraform


def test_ml_runs_on_kaggles_python_whenever_ml_is_tested() -> None:
    assert plan(["ml/src/logad/models.py"]).ml
    assert plan(["libs/log-templates/src/log_templates/parser.py"]).ml
    assert not plan(["dashboard/src/pages/models.tsx"]).ml


# Python files that name another component's folder and need no entry in READS.
NAMED_ONLY = {
    # It writes the code made from the schemas; `task lint` compares them, every time.
    ("contracts/generate.py", "libs"),
    # The end-to-end test runs Playwright from e2e/, and the load test reads k6's results
    # and writes its page: neither runs in a component's tests.
    ("deploy/tests/test_e2e.py", "e2e"),
    ("deploy/tests/test_perf.py", "loadtest"),
    ("deploy/tests/test_perf.py", "docs"),
    # Trained models and exports, which are not in git.
    ("services/detector/tests/test_behaviour.py", "ml"),
    ("services/detector/tests/test_parity.py", "ml"),
}


def named_folders() -> Iterator[tuple[str, str]]:
    """Each Python file with the other top folders it joins to a path: ROOT / "deploy"."""
    tops = {path.split("/")[0] for path in affected.tracked() if "/" in path}
    for path in affected.tracked():
        folder = affected.owner(path)
        if folder is None or folder == "scripts" or not path.endswith(".py"):
            continue
        for node in ast.walk(ast.parse((ROOT / path).read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)):
                continue
            if isinstance(node.right, ast.Constant) and isinstance(node.right.value, str):
                top = node.right.value.split("/")[0]
                if top in tops and top != folder.split("/")[0] and at_the_root(node.left):
                    yield path, top


def at_the_root(joined_to: ast.expr) -> bool:
    """Not a folder further down (ROOT / "deploy" / "e2e"), nor one in pytest's tmp_path."""
    return not isinstance(joined_to, ast.BinOp) and not (
        isinstance(joined_to, ast.Name) and joined_to.id == "tmp_path"
    )


def test_a_folder_read_by_path_is_declared() -> None:
    """An import shows by itself; ROOT / "deploy" / ... does not."""
    found = set(named_folders())
    for path, top in found - NAMED_ONLY:
        node = affected.node(path)
        assert node is not None
        folder = affected.owner(path) or ""
        declared = (*affected.READS.get(node, ()), *affected.READS.get(folder, ()))
        assert any(prefix.startswith(f"{top}/") for prefix in declared), (
            f"{path} reads {top}/: say so in READS (scripts/affected.py)"
        )
    assert found >= NAMED_ONLY, "NAMED_ONLY lists a file that names no such folder"


def test_what_is_declared_exists() -> None:
    for reader, prefixes in affected.READS.items():
        assert reader in {*components(), *affected.tracked()}, reader
        for prefix in prefixes:
            assert any(path.startswith(prefix) for path in affected.tracked()), prefix


# ---------------------------------------------------------------- the command
@pytest.fixture
def commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], str]]:
    """A git repository in the script's place, with two components, a's code using b's. The
    function commits everything as it is and returns the commit."""
    for path, text in {
        "libs/a/src/a/app.py": "import b.core\n",
        "libs/a/tests/test_a.py": "import a.app\n",
        "libs/b/src/b/core.py": "",
        "libs/b/src/b/more.py": "",
        "libs/b/tests/test_b.py": "",
        "libs/c/tests/test_c.py": "",
    }.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    monkeypatch.setattr(affected, "ROOT", tmp_path)
    program = shutil.which("git")
    assert program is not None

    def git(*args: str) -> str:
        for cached in (
            affected.tracked,
            affected.components,
            affected.modules,
            affected.imports,
        ):
            cached.cache_clear()
        done = subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
            [program, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    def everything() -> str:
        git("add", "--all")
        git("commit", "--quiet", "--message", "made")
        return git("rev-parse", "HEAD")

    git("init", "--quiet")
    yield everything
    for cached in (affected.tracked, affected.components, affected.modules, affected.imports):
        cached.cache_clear()


def test_it_writes_what_the_workflow_reads(
    commit: Callable[[], str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = commit()
    (tmp_path / "libs/b/src/b/core.py").write_text("x = 1\n", encoding="utf-8")
    commit()
    for variable in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.setenv(variable, str(tmp_path.parent / variable))
    assert affected.main(["--base", base]) == 0
    written = (tmp_path.parent / "GITHUB_OUTPUT").read_text(encoding="utf-8")
    assert written == "tests=a b\nimages=true\ne2e=true\nml=false\nterraform=false\n"
    page = (tmp_path.parent / "GITHUB_STEP_SUMMARY").read_text(encoding="utf-8")
    assert "| libs/a | `libs/b/src/b/core.py` |" in page
    assert "libs/c" not in page


def test_a_file_that_is_gone_or_moved_counts(commit: Callable[[], str], tmp_path: Path) -> None:
    """A moved file under its old name too: who used it there must notice."""
    base = commit()
    (tmp_path / "libs/b/src/b/core.py").rename(tmp_path / "libs/c/core.txt")
    commit()
    changed = affected.changed_since(base)
    assert set(changed) == {"libs/b/src/b/core.py", "libs/c/core.txt"}
    assert runs_for(*changed) == {"libs/a", "libs/b", "libs/c"}
    assert runs_for("libs/b/src/b/core.py") == {"libs/a", "libs/b"}


def test_when_a_whole_package_is_gone_everything_is_affected(
    commit: Callable[[], str], tmp_path: Path
) -> None:
    """libs/a still imports it, and nothing says any more whose it was."""
    base = commit()
    shutil.rmtree(tmp_path / "libs/b/src")
    commit()
    assert set(plan(affected.changed_since(base)).tests) == {"libs/a", "libs/b", "libs/c"}


def test_a_file_not_added_yet_counts(commit: Callable[[], str], tmp_path: Path) -> None:
    base = commit()
    (tmp_path / "libs/c/tests/test_more.py").write_text("", encoding="utf-8")
    assert affected.changed_since(base) == ["libs/c/tests/test_more.py"]


def test_a_commit_that_is_not_there_stops_it(commit: Callable[[], str]) -> None:
    """CI must not take an unknown base for no change at all."""
    commit()
    with pytest.raises(SystemExit, match="git diff failed"):
        affected.main(["--base", "0" * 40])


def test_everything_is_everything(capsys: pytest.CaptureFixture[str]) -> None:
    assert affected.main(["--everything"]) == 0
    printed = capsys.readouterr().out
    assert all(f"| {component} | `a full run` |" in printed for component in components())


# ---------------------------------------------------------------- the workflow
def test_the_workflow_reads_what_the_script_writes() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    written = affected.outputs(plan([]))
    assert set(jobs["affected"]["outputs"]) == set(written)
    asked = {name: job["if"] for name, job in jobs.items() if "if" in job and name != "ci"}
    assert asked == {
        "test": "needs.affected.outputs.tests != ''",
        "test-py313": "needs.affected.outputs.ml == 'true'",
        "ml": "needs.affected.outputs.ml == 'true'",
        "images": "needs.affected.outputs.images == 'true'",
        "e2e": "needs.affected.outputs.e2e == 'true'",
        "terraform": "needs.affected.outputs.terraform == 'true'",
    }
    assert set(written.values()) == {"", "false"}


def test_the_security_scans_follow_the_change_and_the_quick_ones_always_run() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    assert "if" not in jobs["security"]
    assert jobs["security"]["with"] == {
        "code": "${{ needs.affected.outputs.tests != '' }}",
        "images": "${{ needs.affected.outputs.images == 'true' }}",
    }
    scans = yaml.safe_load((ROOT / ".github/workflows/security.yml").read_text(encoding="utf-8"))
    asked = {name: job.get("if") for name, job in scans["jobs"].items()}
    alone = "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    assert asked == {
        "codeql": f"{alone} || inputs.code",
        "code": "github.event_name == 'pull_request'",  # and after codeql, so only if that ran
        "secrets": None,
        "config": None,
        "images": f"{alone} || inputs.images",
    }


def test_the_last_job_answers_for_every_other() -> None:
    """A job it does not wait for could fail unseen."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    assert set(jobs["ci"]["needs"]) == set(jobs) - {"ci"}
    assert jobs["ci"]["if"] == "always()"
