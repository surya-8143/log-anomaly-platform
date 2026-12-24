"""What the GitHub Actions workflows may use and do (ADR 0084)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.yml"))
PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")


def read(workflow: Path) -> dict[str, Any]:
    told: dict[str, Any] = yaml.safe_load(workflow.read_text(encoding="utf-8"))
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
    allowed = {"ci": {"security"}, "security": {"codeql"}}.get(workflow.stem, set())
    for name, what in writing.items():
        assert what == ({"security-events"} if name in allowed else set()), name
