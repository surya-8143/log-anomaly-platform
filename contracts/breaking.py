"""Fails if contracts/openapi.json would break the API's clients, compared with the same
file at a git revision (ADR 0079): oasdiff's breaking-change check, from its Docker image.

    uv run python contracts/breaking.py                # task api:breaking: against origin/main
    uv run python contracts/breaking.py --base <rev>   # CI: against the pull request's base

A client is the dashboard, a tab of it still open on an older build too, or anything
else that calls the API. What breaks one is an error (`--fail-on ERR`): a route, a
parameter or an answer's field removed, a new required input, a field that may now be
missing. The way to remove something is in two steps:

1. Deprecate it, with the date after which it may go: `deprecated=True` and
   `openapi_extra={"x-sunset": "YYYY-MM-DD"}` on a route (on a field: `Field(deprecated=True,
   json_schema_extra={"x-sunset": ...})`), at least DEPRECATION_DAYS ahead.
2. Remove it in a pull request on or after that date.

A breaking change accepted otherwise is a line in contracts/openapi-accepted.md, added
by the pull request that makes it, so that its review sees it. Only the lines that pull
request adds are given to oasdiff (`--err-ignore`): one accepted before never excuses a
later change.

oasdiff gets a folder with only the three files it compares, read-only, and no network:
it never sees the rest of the repo (`.env` among it), and fetches nothing a document
names (`--allow-external-refs=false`). It runs as this user, not root, where there are
user IDs.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCUMENT = "contracts/openapi.json"
ACCEPTED = "contracts/openapi-accepted.md"
# v1.46.0's linux/amd64 image, pinned by digest: a tag can be moved to other code.
IMAGE = (
    "tufin/oasdiff:v1.46.0@sha256:00cd5ef3284037f9ed40cc1d626c2d0800f65e8f28eabc652b56cf2907cf3cea"
)
DEPRECATION_DAYS = 7  # the least time between deprecating something and its sunset
WORK = ROOT / ".cache"  # where the folder for oasdiff is made (gitignored, on this drive)


@cache
def pinned_image() -> str:
    """The image, pulled once if Docker does not have it yet, quietly: Docker's progress
    lines never mix with oasdiff's report."""
    docker = program("docker")
    have = subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
        [docker, "image", "inspect", IMAGE], capture_output=True, check=False
    )
    if have.returncode != 0:
        pulled = subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
            [docker, "pull", "--quiet", IMAGE],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if pulled.returncode != 0:
            raise SystemExit(f"Docker cannot pull {IMAGE}: {pulled.stderr.strip()}")
    return IMAGE


def as_this_user() -> list[str]:
    """`docker run`'s option to run as this user, where there are user IDs (Linux, macOS):
    the folder is this user's alone, and without capabilities root could not read it.
    Docker Desktop on Windows shares files with no owner to match."""
    if sys.platform == "win32":
        user: list[str] = []
    else:
        user = ["--user", f"{os.getuid()}:{os.getgid()}"]
    return user


@dataclass(frozen=True)
class Verdict:
    breaking: bool
    report: str  # oasdiff's words (its standard output): each change with its check's ID


def program(name: str) -> str:
    """A program's full path."""
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"this check needs {name}: install or start it first")
    return found


def at_revision(revision: str, path: str) -> str | None:
    """A file as it is at a git revision; None if it is not there."""
    shown = subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
        [program("git"), "show", f"{revision}:{path}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if shown.returncode != 0:
        if "does not exist" in shown.stderr or "exists on disk, but not in" in shown.stderr:
            return None
        raise SystemExit(f"git cannot read {path} at {revision}: {shown.stderr.strip()}")
    return shown.stdout


def newly_accepted(before: str | None, now: str) -> str:
    """The lines of the accepted-changes file that this change adds."""
    old = set((before or "").splitlines())
    return "".join(f"{line}\n" for line in now.splitlines() if line.strip() and line not in old)


def check(base: str, revision: str, accepted: str = "") -> Verdict:
    """oasdiff's verdict on going from one OpenAPI document to the other, the accepted
    changes' lines ignored."""
    WORK.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="oasdiff-", dir=WORK) as folder:
        specs = Path(folder)
        (specs / "base.json").write_text(base, encoding="utf-8")
        (specs / "revision.json").write_text(revision, encoding="utf-8")
        (specs / "accepted.md").write_text(accepted, encoding="utf-8")
        run = subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
            [
                program("docker"), "run", "--rm", "--pull", "never",
                "--network", "none", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", *as_this_user(),
                "--volume", f"{specs.as_posix()}:/specs:ro", "--workdir", "/specs",
                pinned_image(),
                "breaking", "base.json", "revision.json",
                "--fail-on", "ERR",
                "--err-ignore", "accepted.md",
                "--deprecation-days-stable", str(DEPRECATION_DAYS),
                "--deprecation-days-beta", str(DEPRECATION_DAYS),
                "--allow-external-refs=false",
                "--color", "never",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )  # fmt: skip
    if run.returncode not in (0, 1):  # Docker's own (125-127), or oasdiff could not read
        raise SystemExit(f"oasdiff did not run ({run.returncode}): {run.stderr.strip()}")
    return Verdict(breaking=run.returncode == 1, report=run.stdout.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="the git revision to compare with")
    args = parser.parse_args(argv)
    base = at_revision(args.base, DOCUMENT)
    if base is None:
        print(f"{DOCUMENT} is not in {args.base}: nothing to compare with")
        return 0
    accepted_file = ROOT / ACCEPTED
    accepted = accepted_file.read_text(encoding="utf-8") if accepted_file.exists() else ""
    verdict = check(
        base,
        (ROOT / DOCUMENT).read_text(encoding="utf-8"),
        newly_accepted(at_revision(args.base, ACCEPTED), accepted),
    )
    print(verdict.report)
    if verdict.breaking:
        print(
            f"\n{DOCUMENT} breaks the API's clients, compared with {args.base}. Deprecate"
            f" first, with an x-sunset at least {DEPRECATION_DAYS} days ahead, and remove"
            f" after it; or, for a change accepted as it is, add a line to {ACCEPTED}"
            " naming the method, the path and the change (ADR 0079).",
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
