"""What the GitHub Actions workflows may use and do (ADR 0084)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from release import PROCESSORS
from scan import LANGUAGES

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.yml"))
PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")


def read(workflow: Path) -> dict[Any, Any]:
    told: dict[Any, Any] = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    return told


def used() -> list[str]:
    """Every Action and workflow used, with the comment beside it."""
    texts = [workflow.read_text(encoding="utf-8") for workflow in WORKFLOWS]
    return [use.strip() for text in texts for use in re.findall(r"^[\s-]*uses:(.*)$", text, re.M)]


def test_every_action_is_pinned_to_a_commit_with_its_version_beside_it() -> None:
    """A tag can be moved to other code; the version is what Dependabot and people read."""
    assert len(used()) > 30
    assert [use for use in used() if not (use.startswith("./") or PINNED.fullmatch(use))] == []


def test_an_action_has_one_version_everywhere() -> None:
    pins = {use for use in used() if not use.startswith("./")}
    repositories = [
        "/".join(use.split("@")[0].split("/")[:2]) + "@" + use.split("@")[1] for use in pins
    ]
    names = {repository.split("@")[0] for repository in repositories}
    assert len(set(repositories)) == len(names)


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda path: path.stem)
def test_a_workflow_only_reads_unless_a_job_says_so(workflow: Path) -> None:
    told = read(workflow)
    assert told["permissions"] == {"contents": "read"}
    writing = {
        name: {what for what, may in job.get("permissions", {}).items() if may != "read"}
        for name, job in told["jobs"].items()
    }
    assert {name: what for name, what in writing.items() if what} == WRITES.get(workflow.stem, {})


# What a job may write, and nothing else. `main` itself takes pull requests only.
WRITES = {
    "ci": {"security": {"security-events"}},
    "security": {"codeql": {"security-events"}},
    "pages": {"publish": {"pages", "id-token"}},
    "release": {
        "build": {"packages", "id-token"},
        "publish": {"contents", "packages", "id-token"},
        "changelog": {"contents", "pull-requests", "issues"},
        "version": {"packages"},
    },
}


def test_a_pull_request_waits_for_every_language_codeql_reads() -> None:
    jobs = read(ROOT / ".github/workflows/security.yml")["jobs"]
    read_by_codeql = jobs["codeql"]["strategy"]["matrix"]["include"]
    assert {one["language"] for one in read_by_codeql} == LANGUAGES
    assert jobs["code"]["needs"] == "codeql"
    assert jobs["code"]["steps"][-1]["run"] == "python3 scripts/scan.py code"


def test_only_what_passed_on_main_is_published() -> None:
    """`workflow_run` runs with the right to write, also after a pull request's run."""
    release = read(ROOT / ".github/workflows/release.yml")
    started = release[True]  # `on`, which YAML reads as a yes
    assert started["workflow_run"] == {
        "workflows": ["ci"],
        "types": ["completed"],
        "branches": ["main"],
    }
    jobs = release["jobs"]
    asked = "github.event.workflow_run"
    assert " ".join(jobs["commit"]["if"].split()) == (
        f"github.event_name != 'workflow_run' || ({asked}.conclusion == 'success' && "
        f"{asked}.event == 'push' && {asked}.head_sha == github.sha)"
    )
    # A job that is skipped takes with it those that need it.
    for name, needs in {
        "build": ["commit"],
        "publish": ["commit", "build"],
        "changelog": ["publish"],
        "version": ["commit", "changelog"],
    }.items():
        assert jobs[name]["needs"] in (needs, needs[0])
        assert "always()" not in jobs[name].get("if", "")


def test_the_website_is_published_from_main_only() -> None:
    """And by a job that runs none of our code: that is built by one which may write nothing."""
    pages = read(ROOT / ".github/workflows/pages.yml")
    started = pages[True]  # `on`
    assert set(started) == {"push", "workflow_dispatch"}
    assert started["push"]["branches"] == ["main"]
    publish = pages["jobs"]["publish"]
    assert publish["if"] == "github.ref == 'refs/heads/main'"  # by hand, any branch can be chosen
    assert publish["needs"] == "build"
    assert [step["uses"].split("@")[0] for step in publish["steps"]] == ["actions/deploy-pages"]
    # What the build takes is in the repository, so a change of it is a push of these.
    assert {"dashboard/**", "contracts/ts/**"} < set(started["push"]["paths"])


def test_a_release_is_never_stopped_halfway() -> None:
    release = read(ROOT / ".github/workflows/release.yml")
    assert release["concurrency"]["cancel-in-progress"] is False


def test_what_is_published_was_built_and_run_on_the_same_processors() -> None:
    ci, release = (read(ROOT / f".github/workflows/{name}.yml") for name in ("ci", "release"))
    machines = ci["jobs"]["images"]["strategy"]["matrix"]["include"]
    assert machines == release["jobs"]["build"]["strategy"]["matrix"]["include"]
    assert tuple(machine["processor"] for machine in machines) == PROCESSORS
