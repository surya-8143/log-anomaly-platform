"""What a change can affect: the components whose tests CI runs for a pull request (ADR 0081).

    python scripts/affected.py --base <commit>   what changed since that commit
    python scripts/affected.py --everything      as CI does on main

A component is affected when its tests could see the change: a file of its own, a file it or
its tests import, through other components too, or one they read by its path (READS). What
is imported is read from the code, so it cannot be out of date. A file that belongs to
nothing known affects everything: a guess here must never skip a test that would have failed.

Only the standard library, and nothing installed: CI runs this before anything else.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# What no test reads and no image holds: pages, and what release-please writes (ADR 0085).
NOTHING = (
    "docs/",
    "README.md",
    "CLAUDE.md",
    "LICENSE",
    "CHANGELOG.md",
    ".github/release-please-manifest.json",
)

# They say what is installed, and the images copy other components' too.
MANIFESTS = ("pyproject.toml", "package.json")

# Files that code reads by path, which no import shows: by the test file that reads them, or
# the component whose source does. A test (scripts/tests/test_affected.py) fails when a
# Python file names another component's folder and is not here.
READS: dict[str, tuple[str, ...]] = {
    "libs/py-common/tests/contracts_testing.py": ("contracts/",),  # schemas and examples
    # It scans what every service builds and parses, against the table of who does.
    "libs/py-common/tests/test_parties.py": (
        "services/",
        "dashboard/src/live/contract.test.ts",
        "deploy/redpanda/",
    ),
    "services/platform-api": ("contracts/",),  # it writes and checks openapi.json
    "services/detector/tests/conftest.py": ("deploy/mlflow/",),  # it starts MLflow's image
    # The rights that the shop gives the controller, which the test uses.
    "services/chaos-controller/tests/test_kubernetes.py": ("deploy/helm/shop/templates/",),
    "dashboard": ("contracts/",),  # the types made from the schemas, and the examples
    "loadtest": ("services/detector/tests/fixtures/",),  # a recorded minute
    # The charts have copies of the shoppers' scripts, and of Prometheus' and Grafana's files.
    # And they start logad with a file of its image, as often as the Models page says.
    "deploy/tests/test_helm.py": (
        "loadtest/src/",
        "observability/",
        "ml/Dockerfile",
        "dashboard/src/pages/models-retraining.tsx",
    ),
    # It asks the same version of Kubernetes as the cluster's.
    "deploy/tests/test_charts_on_kubernetes.py": ("scripts/k8s.py",),
    "deploy/tests/test_machine.py": ("scripts/k8s.py",),  # and so does the machine at Oracle
    # It starts the dashboard's web server, with its settings.
    "deploy/tests/test_dashboard_server.py": (
        "dashboard/nginx.conf",
        "dashboard/api.conf.template",
        "dashboard/Dockerfile",
        "contracts/openapi.json",
    ),
    # It copies a database and puts it back with the owner's command, and has the same nginx.
    "deploy/tests/test_backups.py": ("scripts/server.py", "dashboard/Dockerfile"),
    # It looks into every Dockerfile that Compose builds, and at how the release builds them.
    "deploy/tests/test_containers.py": (
        "dashboard/Dockerfile",
        "ml/Dockerfile",
        "services/",
        ".github/workflows/release.yml",
    ),
    # Which numbers the services publish, for the alerts and dashboards that ask for them.
    "deploy/tests/test_observability.py": ("observability/", "services/"),
    "ml": ("services/detector/tests/fixtures/",),  # `logad record-behaviour` writes them
    "scripts/tests/test_scan.py": ("deploy/helm/",),  # the scan of the charts renders them
    # It installs the charts, gives MLflow the models, and has the Kubernetes of that test.
    "scripts/tests/test_k8s.py": (
        "deploy/helm/",
        "deploy/k8s/",
        "services/detector/tests/fixtures/deployed/",
        "services/chaos-controller/tests/test_kubernetes.py",
    ),
    # What it installs on the server, in which order.
    "scripts/tests/test_server.py": ("deploy/argocd/", "deploy/k8s/", "deploy/policy/"),
}

# Folders without tests of their own that run with the components' (cover.py): what uses their
# files is known, from READS or from plan().
KNOWN = ("e2e", "observability")

# What the running platform is made of: the images, and what the end-to-end test starts.
STACK = ("libs/", "services/", "dashboard/", "loadtest/", "deploy/", "e2e/")
# In one of those folders, and read by Kubernetes or Terraform only: not by Compose, which both
# start.
NOT_COMPOSE = (
    "deploy/argocd/",
    "deploy/helm/",
    "deploy/k8s/",
    "deploy/policy/",
    "deploy/sealed/",
    "deploy/terraform/",
)
# In the detector's tests, and what the end-to-end test runs it with (deploy/e2e/compose.yml).
MODELS = "services/detector/tests/fixtures/deployed/"


# What the retraining's image is made of (ml/Dockerfile, ADR 0107), besides libs/: the
# end-to-end test does not start it.
RETRAINING = ("ml/Dockerfile", "ml/params.yaml", "ml/src/")
IN_IMAGES = ("contracts/ts/", "scripts/scan.py")


@dataclass(frozen=True)
class Plan:
    """What CI runs."""

    tests: tuple[str, ...]  # components, for scripts/cover.py
    images: bool  # build the images, scan them, and start the API and the dashboard from them
    e2e: bool  # the end-to-end tests
    ml: bool  # the models' quality gate, and ml's tests on Kaggle's Python
    terraform: bool  # the machine at Oracle
    why: dict[str, str]  # a file that affects each component


# ---------------------------------------------------------------- what there is
@cache
def tracked() -> tuple[str, ...]:
    """The repository's files, and on a laptop those not added to it yet."""
    return tuple(git("ls-files", "--cached", "--others", "--exclude-standard").splitlines())


@cache
def components() -> tuple[str, ...]:
    """The folders with tests that scripts/cover.py runs. Those of e2e/ run in the
    end-to-end tests alone."""
    folders = {owner(path) for path in tracked() if is_test(path)}
    return tuple(sorted(folder for folder in folders if folder not in (None, "e2e")))


def owner(path: str) -> str | None:
    """The component a file is in, two folders deep in libs/ and services/; None for the
    repository's own files."""
    parts = path.split("/")
    depth = 2 if parts[0] in ("libs", "services") else 1
    if len(parts) <= depth or parts[0].startswith("."):
        return None
    return "/".join(parts[:depth])


def is_test(path: str) -> bool:
    folders, name = path.split("/")[:-1], path.rsplit("/", 1)[-1]
    if "tests" in folders or "test" in folders:
        return True
    return ".test." in name or name.endswith("_test.go")


def node(path: str) -> str | None:
    """A file's place in the graph: a test file stands for itself, since another component
    may import one helper of many; source files stand for their component together."""
    return path if is_test(path) else owner(path)


# ---------------------------------------------------------------- what uses what
def module(path: str) -> str | None:
    """The name another file imports a Python file by: its package in src/, or its own for a
    script or a test helper, which are on pytest's path. None: nothing can import it."""
    folder = owner(path)
    if folder is None or not path.endswith(".py"):
        return None
    below = path.removeprefix(f"{folder}/").split("/")
    if below[0] == "src":
        return below[1] if len(below) > 2 else None
    if len(below) == 1 or (below[0] == "tests" and len(below) == 2):
        name = below[-1].removesuffix(".py")
        return None if name.startswith("test_") or name == "conftest" else name
    return None


@cache
def modules() -> dict[str, str]:
    """Every module of the repository that can be imported by name, with its node."""
    return {name: at for path in tracked() if (name := module(path)) and (at := node(path))}


@cache
def imports() -> dict[str, frozenset[str]]:
    """The nodes each node's Python files import."""
    found: dict[str, set[str]] = {}
    for path in tracked():
        at = node(path)
        if at is None or not path.endswith(".py") or not (ROOT / path).exists():
            continue
        uses = found.setdefault(at, set())
        for statement in ast.walk(ast.parse((ROOT / path).read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(statement, ast.Import):
                names = [alias.name for alias in statement.names]
            elif isinstance(statement, ast.ImportFrom) and statement.module:
                names = [statement.module]  # a relative one names nothing at the top
            tops = {name.split(".")[0] for name in names}
            uses |= {modules()[top] for top in tops if top in modules()}
    return {at: frozenset(uses) for at, uses in found.items()}


def reached(component: str) -> set[str]:
    """Every node a component's tests can run: its own, what those import, and so on."""
    seen: set[str] = set()
    waiting = [at for path in tracked() if owner(path) == component and (at := node(path))]
    while waiting:
        if (at := waiting.pop()) not in seen:
            seen.add(at)
            waiting.extend(imports().get(at, ()))
    return seen


# ---------------------------------------------------------------- what a change affects
def unknown(path: str) -> bool:
    """Whether what uses this file cannot be told: one of the repository's own files, a
    component that is new or gone, or a module that is gone, whose users still name it."""
    if owner(path) not in {*components(), *KNOWN} or path.rsplit("/", 1)[-1] in MANIFESTS:
        return True
    name = module(path)
    return name is not None and name not in modules()


def plan(changed: Iterable[str]) -> Plan:
    files = [path for path in changed if not path.startswith(NOTHING)]
    for path in files:
        if unknown(path):
            return everything(path)
    why: dict[str, str] = {}
    for component in components():
        nodes = reached(component)
        read = tuple(prefix for at in nodes for prefix in READS.get(at, ()))
        for path in files:
            if owner(path) == component or node(path) in nodes or path.startswith(read):
                why.setdefault(component, path)
    running = [
        path
        for path in files
        if path.startswith(STACK) and not path.startswith(NOT_COMPOSE) and not is_test(path)
    ]
    # The dashboard's image is built with the types. The scan looks at the images (ADR 0084).
    in_images = [path for path in files if path.startswith((*RETRAINING, *IN_IMAGES))]
    # The end-to-end tests' own files, which are tests and still change what they do.
    e2e = [path for path in files if path.startswith(("deploy/tests/", "e2e/", MODELS))]
    return Plan(
        tests=tuple(why),
        images=bool(running or in_images),
        e2e=bool(running or e2e),
        ml="ml" in why,
        terraform=any(path.startswith("deploy/terraform/") for path in files),
        why=why,
    )


def everything(because: str) -> Plan:
    return Plan(components(), True, True, True, True, dict.fromkeys(components(), because))


# ---------------------------------------------------------------- the command
def git(*args: str) -> str:
    program = shutil.which("git")
    if program is None:
        raise SystemExit("this needs git")
    done = subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
        [program, "-c", "core.quotepath=off", *args],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if done.returncode != 0:
        raise SystemExit(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def changed_since(base: str) -> list[str]:
    """The files that differ from `base`, committed or not; a renamed one under both its
    names."""
    differ = git("diff", "--name-only", "--no-renames", base, "--").splitlines()
    return differ + git("ls-files", "--others", "--exclude-standard").splitlines()


def outputs(plan: Plan) -> dict[str, str]:
    """For the workflow's conditions, which compare text."""
    return {
        "tests": " ".join(component.rsplit("/", 1)[-1] for component in plan.tests),
        "images": json.dumps(plan.images),
        "e2e": json.dumps(plan.e2e),
        "ml": json.dumps(plan.ml),
        "terraform": json.dumps(plan.terraform),
    }


def report(plan: Plan) -> str:
    """Markdown: what runs, and the change that asks for it."""
    lines = ["### What this change can affect", ""]
    if plan.why:
        lines += ["| Component | Because of |", "| --- | --- |"]
        lines += [f"| {component} | `{path}` |" for component, path in plan.why.items()]
    else:
        lines.append("No component's tests.")
    also = {
        "images": plan.images,
        "end-to-end tests": plan.e2e,
        "models' quality gate": plan.ml,
        "Terraform": plan.terraform,
    }
    lines += ["", ", ".join(f"{name}: {'yes' if on else 'no'}" for name, on in also.items()) + "."]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--base", help="a commit: what changed since then")
    which.add_argument("--everything", action="store_true", help="whatever changed")
    args = parser.parse_args(argv)
    found = everything("a full run") if args.everything else plan(changed_since(args.base))
    print(report(found))
    for variable, text in (
        ("GITHUB_OUTPUT", "".join(f"{k}={v}\n" for k, v in outputs(found).items())),
        ("GITHUB_STEP_SUMMARY", report(found)),
    ):
        if target := os.environ.get(variable):  # set by GitHub Actions
            with Path(target).open("a", encoding="utf-8", newline="\n") as file:
                file.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
