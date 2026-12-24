"""The security scans (scripts/scan.py, ADR 0084): what makes one fail, what it can reach,
and that a scan which saw nothing never passes for a clean one."""

from __future__ import annotations

import io
import json
import re
import subprocess
import tarfile
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import scan
import yaml
from scan import GITLEAKS, ROOT, TRIVY, Finding, Report

MISSING = "None that is high or critical and has a fix."


def vulnerability(cve: str = "CVE-2026-1", fixed: str = "1.1", **more: str) -> dict[str, str]:
    return {
        "VulnerabilityID": cve,
        "PkgName": "libthing",
        "InstalledVersion": "1.0",
        "FixedVersion": fixed,
        "Severity": "HIGH",
        **more,
    }


def told(*found: dict[str, str], **system: Any) -> dict[str, Any]:
    """Trivy's report on an image."""
    return {
        "Metadata": {"OS": {"Family": "debian", "Name": "12.15", **system}},
        "Results": [{"Target": "debian", "Vulnerabilities": list(found)}, {"Target": "Python"}],
    }


def ended(code: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, out, err)


# ---------------------------------------------------------------- the images
def test_only_a_vulnerability_with_a_fix_fails() -> None:
    report = scan.read_vulnerabilities(told(vulnerability(), vulnerability("CVE-2026-2", "")))
    assert report.fails == [Finding("HIGH", "CVE-2026-1", "libthing", ("1.0", "1.1"))]
    assert report.unfixed == {"CVE-2026-2"}
    assert report.problem is None


def test_a_vulnerability_without_the_field_has_no_fix() -> None:
    bare = vulnerability()
    del bare["FixedVersion"]
    assert scan.read_vulnerabilities(told(bare)).fails == []


@pytest.mark.parametrize(
    ("report", "why"),
    [
        ({}, "recognised nothing"),
        ({"Results": None}, "recognised nothing"),
        (told(EOSL=True), r"debian 12\.15 is no longer maintained"),
    ],
)
def test_a_scan_that_cannot_find_anything_is_a_problem(report: dict[str, Any], why: str) -> None:
    assert re.search(why, scan.read_vulnerabilities(report).problem or "")


def test_an_image_without_an_operating_system_can_pass() -> None:
    """shop-payments' is one Go program."""
    report = {"Metadata": {}, "Results": [{"Target": "shop-payments", "Type": "gobinary"}]}
    assert scan.read_vulnerabilities(report) == Report()


def test_the_page_has_a_vulnerability_once_with_its_images() -> None:
    high = Finding("HIGH", "CVE-2026-1", "libthing", ("1.0", "1.1"))
    critical = Finding("CRITICAL", "CVE-2026-9", "a|b", ("2.0", "2.1"))
    page = scan.images_page(
        {
            "log-anomaly-platform/detector:local": Report([high, high], {"CVE-2026-2"}),
            "log-anomaly-platform/correlator:local": Report([critical, high], {"CVE-2026-2"}),
            "log-anomaly-platform/mlflow:3.18.1": Report(problem="Trivy failed: no room"),
        }
    )
    rows = [line for line in page.splitlines() if line.startswith("| ")][2:]
    assert rows == [
        r"| CRITICAL | CVE-2026-9 | a\|b | 2.0 | 2.1 | correlator |",
        "| HIGH | CVE-2026-1 | libthing | 1.0 | 1.1 | detector, correlator |",
    ]
    assert "- **mlflow**: Trivy failed: no room" in page
    assert "Scanned: detector, correlator, mlflow. 1 more," in page
    assert MISSING not in page


def fake_docker(monkeypatch: pytest.MonkeyPatch, reports: dict[str, Report]) -> None:
    monkeypatch.setattr(scan, "built_images", lambda: list(reports))
    monkeypatch.setattr(scan, "run", lambda *_: ended(0))
    monkeypatch.setattr(scan, "update_list", lambda: None)
    monkeypatch.setattr(scan, "scan_image", lambda image: reports[image])


@pytest.mark.parametrize(
    ("report", "code"),
    [
        (Report(), 0),
        (Report(unfixed={"CVE-2026-2"}), 0),
        (Report([Finding("HIGH", "CVE-2026-1", "libthing", ("1.0", "1.1"))]), 1),
        (Report(problem="Trivy failed"), 1),
    ],
)
def test_one_image_decides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, report: Report, code: int
) -> None:
    fake_docker(monkeypatch, {"x/clean:local": Report(), "x/this:local": report})
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "page.md"))
    assert scan.main(["images"]) == code
    page = (tmp_path / "page.md").read_text(encoding="utf-8")
    assert "Scanned: clean, this." in page


def test_an_image_that_is_not_built_stops_the_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_docker(monkeypatch, {"x/here:local": Report(), "x/gone:local": Report()})
    monkeypatch.setattr(scan, "run", lambda *command: ended(int(command[-1] == "x/gone:local")))
    with pytest.raises(SystemExit, match="not built here: x/gone:local\n"):
        scan.main(["images"])


@pytest.mark.usefixtures("docker")
def test_every_dockerfile_of_the_project_is_an_image_that_is_scanned() -> None:
    dockerfiles = {
        path.parent.name
        for path in ROOT.glob("*/**/Dockerfile")
        if not {"node_modules", ".cache", ".venv"} & set(path.parts)
    }
    assert {scan.short(image) for image in scan.built_images()} == dockerfiles


@pytest.mark.usefixtures("docker")
def test_an_image_docker_does_not_have_is_a_problem() -> None:
    """Trivy gets nothing to read, and neither program waits for the other for ever."""
    scan.pull(TRIVY)
    scan.LIST.mkdir(parents=True, exist_ok=True)
    report = scan.scan_image("log-anomaly-platform/there-is-none:local")
    assert "Trivy failed" in (report.problem or "")


# ---------------------------------------------------------------- the settings
@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """A git repository in this one's place; the function writes a file in it."""
    monkeypatch.setattr(scan, "ROOT", tmp_path)
    scan.output("git", "init", "--quiet")

    def write(path: str, text: str) -> None:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")

    write(scan.EXCEPTIONS, "misconfigurations: []\n")
    return write


UNSAFE = 'FROM alpine:3.24\nUSER root\nCMD ["sh"]\n'
SAFE = UNSAFE.replace("root", "nobody")


def accepted(until: date) -> str:
    entry = {"id": "DS-0002", "statement": "a test", "expired_at": until}
    return yaml.safe_dump({"misconfigurations": [entry]})


@pytest.mark.usefixtures("docker")
def test_trivy_fails_an_unsafe_dockerfile_unless_it_is_accepted_for_now(
    repository: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    today = datetime.now(UTC).date()
    repository("app/Dockerfile", UNSAFE)
    assert scan.main(["config"]) == 1
    assert "| HIGH | DS-0002 | app/Dockerfile:2 |" in capsys.readouterr().out
    repository(scan.EXCEPTIONS, accepted(today + timedelta(days=2)))
    assert scan.main(["config"]) == 0
    repository(scan.EXCEPTIONS, accepted(today - timedelta(days=2)))
    assert scan.main(["config"]) == 1
    repository("app/Dockerfile", SAFE)
    assert scan.main(["config"]) == 0
    assert "Files looked at: 1." in capsys.readouterr().out


@pytest.mark.usefixtures("docker")
def test_trivy_with_no_file_to_look_at_fails(repository: Callable[..., None]) -> None:
    repository("page.md", "nothing to scan\n")
    assert scan.main(["config"]) == 1


def test_trivy_sees_new_files_and_none_that_git_ignores(
    repository: Callable[..., None], tmp_path: Path
) -> None:
    repository(".gitignore", ".env\n")
    repository(".env", "PASSWORD=not for a scanner\n")
    repository("gone.txt", "")
    scan.output("git", "add", "--all")
    (tmp_path / "gone.txt").unlink()
    repository("not added/Dockerfile", SAFE)
    with tarfile.open(fileobj=io.BytesIO(scan.files())) as archive:
        assert set(archive.getnames()) == {
            ".gitignore",
            scan.EXCEPTIONS,
            "not added/Dockerfile",
        }


def test_a_setting_without_a_line_names_its_file() -> None:
    one = {"ID": "DS-0002", "Title": "Root", "Severity": "HIGH", "CauseMetadata": {}}
    scanned, report = scan.read_settings(
        {"Results": [{"Target": "a/Dockerfile", "Misconfigurations": [one]}]}
    )
    assert scanned == ["a/Dockerfile"]
    assert report.fails == [Finding("HIGH", "DS-0002", "a/Dockerfile", ("Root", ""))]


# ---------------------------------------------------------------- the secrets
@pytest.mark.parametrize(
    ("found", "failed", "says"),
    [
        (ended(0, "", "INF 113 commits scanned.\nINF no leaks found"), False, "None, in 113"),
        (ended(1, "File: x\nSecret: REDACTED", "INF 113 commits scanned."), True, "File: x"),
        # A history it could not read: gitleaks finds nothing in it, and that is no answer.
        (ended(0, "", "INF 0 commits scanned.\nINF no leaks found"), True, "0 commits"),
        (ended(0, "", "ERR failed to scan"), True, "failed to scan"),
        (ended(126, "", "docker: no room"), True, "docker: no room"),
    ],
)
def test_no_secret_is_an_answer_only_when_commits_were_read(
    found: subprocess.CompletedProcess[str], failed: bool, says: str
) -> None:
    page, answer = scan.read_secrets(found)
    assert answer is failed
    assert says in page


@pytest.mark.usefixtures("docker")
def test_gitleaks_finds_a_key_that_a_later_commit_removed(
    repository: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    def commit() -> None:
        scan.output("git", "add", "--all")
        who = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        scan.output("git", *who, "commit", "--quiet", "--message", "made")

    commit()
    assert scan.main(["secrets"]) == 0
    assert "None, in 1 commits." in capsys.readouterr().out
    planted = "AK" + "IA" + "QZ7RWK3MXT5BVN2P"  # looks like one of Amazon's; in two parts here
    repository("settings.py", f'aws = "{planted}"\n')
    commit()
    repository("settings.py", "aws = None\n")
    commit()
    assert scan.main(["secrets"]) == 1
    page = capsys.readouterr().out
    assert "aws-access-token" in page
    assert planted not in page


def test_a_clone_without_its_history_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "output", lambda *_: "true\n")
    with pytest.raises(SystemExit, match="git fetch --unshallow"):
        scan.main(["secrets"])


# ---------------------------------------------------------------- what a scanner may do
def test_a_scanner_has_no_network_and_sees_no_folder_unless_it_says_so() -> None:
    command = " ".join(scan.contained(TRIVY, "image"))
    assert "--network none" in command
    assert "--cap-drop ALL --security-opt no-new-privileges" in command
    assert "--volume" not in command
    assert "docker.sock" not in command


def test_what_a_scanner_sees_is_read_only() -> None:
    assert scan.volume(Path("C:/here"), "/there") == ("--volume", "C:/here:/there:ro")


def test_only_the_download_has_a_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """And it sees nothing but the list's folder."""
    commands: list[tuple[str, ...]] = []

    def run(*command: str, **_: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return ended(0, json.dumps({}))

    monkeypatch.setattr(scan, "run", run)
    monkeypatch.setattr(scan, "LIST", tmp_path / "list")
    scan.update_list()
    scan.trivy("true", "config", sent=b"")
    download, scanning = commands
    assert "none" not in download
    assert [part for part in download if ":/" in part] == [f"{tmp_path.as_posix()}/list:/list"]
    assert scanning[scanning.index("--network") + 1] == "none"
    assert all(part.endswith(":ro") for part in scanning if ":/" in part)


def test_a_program_that_is_missing_says_so() -> None:
    with pytest.raises(SystemExit, match="this scan needs no-such-program"):
        scan.output("no-such-program")
    with pytest.raises(SystemExit, match="git rev-parse failed"):
        scan.output("git", "rev-parse", "--verify", "no-such-commit")


# ---------------------------------------------------------------- the pins and exceptions
def test_the_scanners_are_pinned_by_digest() -> None:
    for image in (TRIVY, GITLEAKS):
        assert re.fullmatch(r"ghcr\.io/[\w./-]+:v?\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", image)


def test_gitleaks_is_the_version_of_the_commit_hook() -> None:
    hooks = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    (rev,) = [repo["rev"] for repo in hooks["repos"] if repo["repo"].endswith("/gitleaks")]
    assert f":{rev}@" in GITLEAKS


def problems(exceptions: dict[str, Any]) -> list[str]:
    """What is wrong with .trivyignore.yaml: Trivy itself accepts an entry without a reason,
    and one without an end counts for ever."""
    found = [
        f"unknown section {section}"
        for section in exceptions
        if section not in ("vulnerabilities", "misconfigurations")
    ]
    for entry in [one for entries in exceptions.values() for one in entries or []]:
        if not str(entry.get("statement") or "").strip():
            found.append(f"{entry['id']} has no reason (statement)")
        if not isinstance(entry.get("expired_at"), date):
            found.append(f"{entry['id']} has no date to end on (expired_at)")
    return found


def test_every_exception_has_a_reason_and_an_end() -> None:
    assert problems(yaml.safe_load((ROOT / scan.EXCEPTIONS).read_text(encoding="utf-8"))) == []


def test_an_exception_without_them_is_noticed() -> None:
    whole = {"id": "CVE-1", "statement": "why", "expired_at": date(2027, 1, 31)}
    assert problems({"vulnerabilities": [whole], "misconfigurations": None}) == []
    assert problems({"vulnerabilities": [{"id": "CVE-1", "statement": " "}]}) == [
        "CVE-1 has no reason (statement)",
        "CVE-1 has no date to end on (expired_at)",
    ]
    assert problems({"secrets": []}) == ["unknown section secrets"]
