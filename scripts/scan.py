"""The security scans (ADR 0084): the same on a laptop and in CI (security.yml).

    python scripts/scan.py images    known vulnerabilities in the images Compose builds
    python scripts/scan.py config    unsafe settings in Dockerfiles, Kubernetes, Terraform;
                                     for the Helm charts it needs helm
    python scripts/scan.py secrets   passwords and keys in the repository, and in its history
    python scripts/scan.py code      what CodeQL found in a pull request; only in its CI run

`images` and `config` fail on what Trivy rates HIGH or CRITICAL: for a vulnerability, only
one with a fix, since the others leave nothing to do but wait. A finding accepted for a while
goes into .trivyignore.yaml, with the reason and the date it expires. `secrets` fails on
anything gitleaks finds. `code` fails on a serious finding that the pull request adds (ADR
0086).

The scanners read files that anyone may have written, and one of them (Trivy) was itself
taken over in March 2026. So each runs from an image pinned by its digest, without a network,
without Docker's socket and without rights, and sees only what it scans: never `.env`. The
one step with a network downloads Trivy's list of vulnerabilities, and has nothing else in
its container.

What Trivy scans is sent to it through a pipe and unpacked in its container. Read through
Docker Desktop's shared folders instead, the largest image took 130 seconds, not 9.

Only the standard library, and nothing installed: CI runs this without uv.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
LIST = ROOT / ".cache/trivy"  # Trivy's list of vulnerabilities, 1.9 GB; renewed daily
EXCEPTIONS = ".trivyignore.yaml"
RULES = ".gitleaks.toml"

# Pinned by digest, for amd64 and arm64: a tag can be moved to other code, and trivy:0.69.5
# and 0.69.6 on Docker Hub were an attacker's. Moved by hand (ADR 0084).
TRIVY = (
    "ghcr.io/aquasecurity/trivy:0.77.0"
    "@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
)
# The version of the pre-commit hook (.pre-commit-config.yaml).
GITLEAKS = (
    "ghcr.io/gitleaks/gitleaks:v8.30.1"
    "@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f"
)

SERIOUS = ("CRITICAL", "HIGH")
AT_ONCE = 3  # images scanned at the same time: each takes up to 1 GB of memory


@dataclass(frozen=True, order=True)
class Finding:
    """A row of the report."""

    severity: str  # CRITICAL sorts before HIGH
    id: str
    what: str  # the package, or the file and line
    details: tuple[str, ...]


@dataclass
class Report:
    """What a scan found in one image, or in the repository's files."""

    fails: list[Finding] = field(default_factory=list)
    unfixed: set[str] = field(default_factory=set)  # vulnerabilities without a fix yet
    problem: str | None = None  # why the scan says nothing: that fails too


# ---------------------------------------------------------------- programs and containers
def program(name: str) -> str:
    """A program's full path."""
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"this needs {name}: install or start it first")
    return found


def run(*command: str, sent: IO[bytes] | bytes | None = None) -> subprocess.CompletedProcess[str]:
    """`sent`: what the program reads as its input."""
    with (
        subprocess.Popen(  # noqa: S603 (fixed programs; arguments made here)
            [program(command[0]), *command[1:]],
            cwd=ROOT,
            stdin=subprocess.PIPE if isinstance(sent, bytes) else sent or subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as running
    ):
        out, err = running.communicate(sent if isinstance(sent, bytes) else None)
    texts = (text.decode("utf-8", errors="replace") for text in (out, err))
    return subprocess.CompletedProcess(command, running.returncode, *texts)


def output(*command: str) -> str:
    done = run(*command)
    if done.returncode != 0:
        raise SystemExit(f"{' '.join(command[:2])} failed: {done.stderr.strip()}")
    return done.stdout


def pull(image: str) -> None:
    """Once, if Docker does not have it yet."""
    if run("docker", "image", "inspect", image).returncode != 0:
        output("docker", "pull", "--quiet", image)


def contained(
    image: str, *args: str, options: Sequence[str] = (), network: bool = False
) -> list[str]:
    """The command that runs a scanner. `options`: more of `docker run`'s, such as what it
    sees of this machine."""
    command = ["docker", "run", "--rm", "--interactive", "--pull", "never"]
    command += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
    if not network:
        command += ["--network", "none"]
    if sys.platform != "win32":  # Docker Desktop shares files with no owner to match
        command += ["--user", f"{os.getuid()}:{os.getgid()}"]
    return [*command, *options, image, *args]


def volume(ours: Path, inside: str) -> tuple[str, str]:
    """What a container sees of this machine, and cannot change."""
    return "--volume", f"{ours.as_posix()}:{inside}:ro"


def trivy(unpack: str, *args: str, sent: IO[bytes] | bytes) -> subprocess.CompletedProcess[str]:
    """Trivy, on what it is sent. `unpack` puts that in place, in the container's folder for
    temporary files."""
    return run(
        *contained(
            TRIVY, "-c", f'{unpack} && exec trivy "$@"', "trivy", *args, "--quiet",
            options=[
                "--entrypoint", "sh", "--workdir", "/tmp",  # noqa: S108 (in the container)
                *volume(LIST, "/list"), *volume(ROOT / EXCEPTIONS, f"/{EXCEPTIONS}"),
            ],
        ),
        sent=sent,
    )  # fmt: skip


def trivy_on_image(image: str, *args: str) -> subprocess.CompletedProcess[str]:
    with subprocess.Popen(  # noqa: S603 (a fixed program; arguments made here)
        [program("docker"), "save", image], stdout=subprocess.PIPE
    ) as saved:
        told = trivy(
            "cat > image.tar", "image", "--input", "image.tar", *args, sent=saved.stdout or b""
        )
    if told.returncode == 0 and saved.returncode != 0:
        return subprocess.CompletedProcess([], 1, "", "Docker did not export all of the image")
    return told


# A report on what is serious and not accepted.
REPORT = ("--severity", ",".join(SERIOUS), "--ignorefile", f"/{EXCEPTIONS}", "--format", "json")


# ---------------------------------------------------------------- the images
def built_images() -> list[str]:
    """What Compose builds, in any profile; the others are made by somebody else. No
    variable is filled in, so no secret of `.env` is read."""
    config = output(
        "docker", "compose", "--profile", "*", "config",
        "--no-interpolate", "--no-env-resolution", "--format", "json",
    )  # fmt: skip
    services = json.loads(config)["services"].values()
    return sorted({service["image"] for service in services if "build" in service})


def short(image: str) -> str:
    """log-anomaly-platform/detector:local is `detector`."""
    return image.rsplit("/", 1)[-1].split(":")[0]


def update_list() -> None:
    LIST.mkdir(parents=True, exist_ok=True)
    download = ("image", "--download-db-only", "--cache-dir", "/list", "--quiet")
    share = ("--volume", f"{LIST.as_posix()}:/list")
    output(*contained(TRIVY, *download, options=share, network=True))


def scan_image(image: str) -> Report:
    told = trivy_on_image(
        image, *REPORT, "--scanners", "vuln",
        "--cache-dir", "/list", "--cache-backend", "memory",
        "--skip-db-update", "--skip-java-db-update", "--offline-scan",
    )  # fmt: skip
    if told.returncode != 0:
        return Report(problem=f"Trivy failed: {told.stderr.strip()}")
    return read_vulnerabilities(json.loads(told.stdout))


def read_vulnerabilities(told: dict[str, Any]) -> Report:
    """Trivy's report on one image."""
    results = told.get("Results") or []
    system = (told.get("Metadata") or {}).get("OS") or {}
    if not results:
        return Report(problem="Trivy recognised nothing in it")
    if system.get("EOSL"):
        # Nothing would have a fix any more, and the scan would always pass.
        named = f"{system.get('Family')} {system.get('Name')}"
        return Report(problem=f"{named} is no longer maintained: move to a newer base image")
    report = Report()
    for one in (one for result in results for one in result.get("Vulnerabilities") or []):
        if fixed := one.get("FixedVersion"):
            details = (one["InstalledVersion"], fixed)
            finding = Finding(one["Severity"], one["VulnerabilityID"], one["PkgName"], details)
            report.fails.append(finding)
        else:
            report.unfixed.add(one["VulnerabilityID"])
    return report


def images() -> tuple[str, bool]:
    names = built_images()
    absent = [name for name in names if run("docker", "image", "inspect", name).returncode != 0]
    if absent:
        raise SystemExit(
            f"not built here: {', '.join(absent)}\n"
            'build them first: docker compose --profile "*" build'
        )
    pull(TRIVY)
    update_list()
    with ThreadPoolExecutor(AT_ONCE) as pool:
        reports = dict(zip(names, pool.map(scan_image, names), strict=True))
    return images_page(reports), any(r.fails or r.problem for r in reports.values())


def images_page(reports: dict[str, Report]) -> str:
    """Markdown: a vulnerability once, with the images that have it."""
    where: dict[Finding, list[str]] = {}
    for image, report in reports.items():
        for finding in sorted(set(report.fails)):
            where.setdefault(finding, []).append(short(image))
    lines = ["### Known vulnerabilities in the images", ""]
    if where:
        lines += table(
            ("Severity", "Vulnerability", "Package", "Installed", "Fixed in", "Images"),
            ((f.severity, f.id, f.what, *f.details, ", ".join(where[f])) for f in sorted(where)),
        )
    else:
        lines.append("None that is high or critical and has a fix.")
    lines += [f"- **{short(i)}**: {r.problem}" for i, r in reports.items() if r.problem]
    unfixed = {one for report in reports.values() for one in report.unfixed}
    lines += [
        "",
        f"Scanned: {', '.join(short(image) for image in reports)}. {len(unfixed)} more, high or"
        " critical, have no fix yet; they do not fail this check (ADR 0084).",
    ]
    return "\n".join(lines) + "\n"


def table(titles: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    lines = [f"| {' | '.join(titles)} |", f"| {' | '.join('---' for _ in titles)} |"]
    for row in rows:
        cells = [" ".join(cell.split()).replace("|", "\\|") for cell in row]
        lines.append(f"| {' | '.join(cells)} |")
    return lines


# ---------------------------------------------------------------- the settings
def config() -> tuple[str, bool]:
    pull(TRIVY)
    LIST.mkdir(parents=True, exist_ok=True)
    told = trivy(
        "mkdir repo && tar -xf - -C repo",
        "config", "repo", *REPORT, "--skip-check-update", "--cache-dir", "cache",
        sent=files(),
    )  # fmt: skip
    if told.returncode != 0:
        raise SystemExit(f"Trivy failed: {told.stderr.strip()}")
    scanned, report = read_settings(json.loads(told.stdout))
    return config_page(scanned, report), bool(report.fails or report.problem)


def rendered_charts() -> dict[str, str]:
    """What Helm makes of the charts, by the name of a file. Trivy cannot make it: each chart
    is packed with the library first, which git does not have. Once as on a laptop, and once
    more with each other file of settings."""
    with tempfile.TemporaryDirectory() as folder:
        charts = Path(folder) / "helm"  # a copy: Helm packs the library into it
        if not (ROOT / "deploy/helm").is_dir():
            return {}
        shutil.copytree(ROOT / "deploy/helm", charts, ignore=shutil.ignore_patterns("*.tgz"))
        made = {}
        for chart in sorted(path.parent for path in charts.glob("*/Chart.yaml")):
            if re.search(r"^type: library$", (chart / "Chart.yaml").read_text("utf-8"), re.M):
                continue
            output("helm", "dependency", "build", str(chart))
            local = [file for file in [chart / "values-local.yaml"] if file.exists()]
            others = sorted(set(chart.glob("values-*.yaml")) - set(local))
            for files in [local, *([*local, other] for other in others)]:
                values = [word for file in files for word in ("--values", str(file))]
                name = "-".join([chart.name, *(file.stem.split("-")[1] for file in files)])
                made[f"rendered/{name}.yaml"] = output(
                    "helm", "template", chart.name, str(chart), "--namespace", chart.name, *values
                )
        return made


def files() -> bytes:
    """A tar archive of the repository's files as they are now, those not added yet too, and
    none that git ignores; and of the charts as Helm renders them."""
    listed = output("git", "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for path in filter(None, listed.split("\0")):
            if (ROOT / path).is_file():  # not one that is deleted and not committed yet
                tar.add(ROOT / path, arcname=path)
        for path, text in rendered_charts().items():
            about = tarfile.TarInfo(path)
            about.size = len(text.encode())
            tar.addfile(about, io.BytesIO(text.encode()))
    return archive.getvalue()


def read_settings(told: dict[str, Any]) -> tuple[list[str], Report]:
    """The files that Trivy looked at, and what it says of them."""
    results = told.get("Results") or []
    if not results:
        return [], Report(problem="Trivy found no file to look at")
    report = Report()
    for result in results:
        for one in result.get("Misconfigurations") or []:
            line = (one.get("CauseMetadata") or {}).get("StartLine")
            place = f"{result['Target']}:{line}" if line else result["Target"]
            details = (one["Title"], one.get("Resolution", ""))
            report.fails.append(Finding(one["Severity"], one["ID"], place, details))
    return sorted({result["Target"] for result in results}), report


def config_page(scanned: list[str], report: Report) -> str:
    lines = ["### Unsafe settings", ""]
    if report.fails:
        lines += table(
            ("Severity", "Rule", "Where", "What", "Instead"),
            ((f.severity, f.id, f.what, *f.details) for f in sorted(set(report.fails))),
        )
    else:
        lines.append(report.problem or "None that is high or critical.")
    return "\n".join([*lines, "", f"Files looked at: {len(scanned)}."]) + "\n"


# ---------------------------------------------------------------- the secrets
def secrets() -> tuple[str, bool]:
    if output("git", "rev-parse", "--is-shallow-repository").strip() == "true":
        raise SystemExit("this clone has only the last commits: git fetch --unshallow")
    pull(GITLEAKS)
    history = Path(output("git", "rev-parse", "--path-format=absolute", "--git-dir").strip())
    # git refuses a repository that belongs to another user, unless told so.
    trusted = [
        "--env", "GIT_CONFIG_COUNT=1",
        "--env", "GIT_CONFIG_KEY_0=safe.directory",
        "--env", "GIT_CONFIG_VALUE_0=*",
    ]  # fmt: skip
    sees = [*volume(history, "/repo/.git"), *volume(ROOT / RULES, "/rules.toml")]
    found = run(
        *contained(
            GITLEAKS, "git", "/repo", "--config", "/rules.toml",
            "--redact", "--verbose", "--no-banner", "--no-color", options=[*sees, *trusted],
        )
    )  # fmt: skip
    return read_secrets(found)


def read_secrets(found: subprocess.CompletedProcess[str]) -> tuple[str, bool]:
    """gitleaks' own words, each secret already hidden. It passes only if it says that it
    read some commits: a history it could not open has no secrets either."""
    commits = re.search(r"\b([1-9]\d*) commits scanned", found.stderr)
    clean = found.returncode == 0 and commits is not None
    if clean and commits:
        told = f"None, in {commits[1]} commits."
    else:
        told = f"```text\n{found.stdout.strip()}\n{found.stderr.strip()}\n```"
    return f"### Passwords and keys in the repository\n\n{told}\n", not clean


# ---------------------------------------------------------------- the code
# What security.yml has CodeQL read; a test compares the two.
LANGUAGES = {"actions", "go", "javascript-typescript", "python"}
WAIT_S = 120  # for GitHub to take in what CodeQL handed in: it has, before the jobs end


def code() -> tuple[str, bool]:
    asked = [os.environ.get(name, "") for name in ("GITHUB_REF", "GITHUB_SHA", "GITHUB_BASE_REF")]
    ref, commit, base = asked
    if not all(asked):
        raise SystemExit("CodeQL runs on GitHub: this reads its findings in a pull request's run")
    found = findings(ref, commit)
    if isinstance(found, str):
        return code_page([], 0, problem=found), True
    known = {alert["number"] for alert in github("alerts", ref=f"refs/heads/{base}", state="open")}
    added = [one for one in found if one["state"] != "dismissed" and one["number"] not in known]
    fails = [finding for one in added if (finding := read_alert(one))]
    return code_page(fails, len(added) - len(fails)), bool(fails)


def github(what: str, **asked: str) -> list[dict[str, Any]]:
    """All pages of what GitHub knows of CodeQL's `alerts` or `analyses`."""
    path = f"repos/{{owner}}/{{repo}}/code-scanning/{what}?{urlencode({**asked, 'per_page': 100})}"
    pages = json.loads(output("gh", "api", "--paginate", "--slurp", path))
    return [one for page in pages for one in page]


def findings(ref: str, commit: str) -> list[dict[str, Any]] | str:
    """What CodeQL found in this commit, once GitHub has it from every language, or what is
    still missing. GitHub's own check, `CodeQL`, does not wait: it ends after the first
    language, and changes when another brings a finding."""
    until = time.monotonic() + WAIT_S
    while True:
        analyses = [one for one in github("analyses", ref=ref) if one["commit_sha"] == commit]
        found = [one for one in github("alerts", ref=ref) if one["state"] != "fixed"]
        missing = LANGUAGES - {language(one) for one in analyses}
        # An analysis with results whose findings are not listed yet.
        listed = {language(one["most_recent_instance"]) for one in found}
        missing |= {language(one) for one in analyses if one["results_count"]} - listed
        if not missing:
            return found
        if time.monotonic() > until:
            return f"GitHub does not have CodeQL's findings yet for: {', '.join(sorted(missing))}"
        time.sleep(5)


def language(one: dict[str, Any]) -> str:
    """Of an analysis, or of the place of a finding."""
    return str(one["category"]).removeprefix("/language:")


def read_alert(alert: dict[str, Any]) -> Finding | None:
    """None if it is not serious. A finding about security has a level; others, such as a
    comparison that is always true, only say whether they are errors. GitHub's own check draws
    the line at the same place."""
    rule = alert["rule"]
    level = str(rule.get("security_severity_level") or rule["severity"]).upper()
    if level not in (*SERIOUS, "ERROR"):
        return None
    place = alert["most_recent_instance"]["location"]
    where = f"{place['path']}:{place['start_line']}"
    return Finding(level, rule["id"], where, (rule["description"], alert["html_url"]))


def code_page(fails: list[Finding], others: int, problem: str | None = None) -> str:
    lines = ["### Unsafe code", ""]
    if fails:
        lines += table(
            ("Severity", "Rule", "Where", "What", "On GitHub"),
            ((f.severity, f.id, f.what, *f.details) for f in sorted(fails)),
        )
        lines += [
            "",
            "If one is wrong, dismiss it on its page, with the reason, and run this again.",
        ]
    else:
        lines.append(problem or "This pull request adds nothing serious.")
    if others:
        lines += ["", f"{others} less serious, which do not fail this check (ADR 0086)."]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- the command
SCANS: dict[str, Callable[[], tuple[str, bool]]] = {
    "images": images,
    "config": config,
    "secrets": secrets,
    "code": code,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("scan", choices=SCANS)
    page, failed = SCANS[parser.parse_args(argv).scan]()
    print(page)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):  # the run's page, in GitHub Actions
        with Path(summary).open("a", encoding="utf-8", newline="\n") as file:
            file.write(page)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
