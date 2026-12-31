"""The published images (scripts/release.py, ADR 0085): what is signed, what is listed for
deployment, and that nothing is listed which is not ours. The registry and cosign are played
here; release.yml verifies the real ones before it lists them."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import release
import scan
from release import COSIGN, PROCESSORS, REGISTRY

COMMIT = "c" * 40
JOINED, AMD, ARM = (f"sha256:{digit * 64}" for digit in "123")
DETECTOR = f"{REGISTRY}/detector:{COMMIT}@{JOINED}"


def ended(code: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, out, err)


class Registry:
    """Docker, cosign and Trivy: what they were asked, and what the registry answers."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.processor = "amd64"
        self.pushed = f"{COMMIT}-amd64: digest: {AMD} size: 1234\n"
        self.digest = JOINED
        self.platforms = {"amd64": AMD, "arm64": ARM}
        self.unsigned: str | None = None  # an image whose verification fails
        self.failing = ("", 0)  # a command about the detector, and how many times it still fails
        self.waited: list[float] = []
        self.contents: dict[str, Any] = {
            "metadata": {"component": {"name": "image.tar"}},
            "components": [{"name": "libc6"}],
        }
        self.attested: list[dict[str, Any]] = []
        self.signed = ""  # what cosign says of a signed list of contents

    def output(self, *command: str) -> str:
        line = " ".join(command)
        self.asked.append(line)
        if self.unsigned and "cosign" in line and " verify" in line and self.unsigned in line:
            raise SystemExit("docker run failed: no matching signatures")
        text, times = self.failing
        if times and text in line and "/detector" in line:
            self.failing = (text, times - 1)
            raise SystemExit("docker failed: blob unknown to registry")
        if " attest " in line:
            folder = next(part for part in command if part.endswith(":/in:ro"))
            told = Path(folder.removesuffix(":/in:ro")) / "contents.json"
            self.attested.append(json.loads(told.read_text(encoding="utf-8")))
        if " verify-attestation " in line:
            return self.signed
        if command[:2] == ("docker", "version"):
            return f"{self.processor}\n"
        if command[:2] == ("docker", "push"):
            return self.pushed
        if "inspect" in command:
            entries = [
                {"digest": digest, "platform": {"os": "linux", "architecture": processor}}
                for processor, digest in self.platforms.items()
            ]
            other = {"digest": "x", "platform": {"os": "unknown", "architecture": "unknown"}}
            return json.dumps({"digest": self.digest, "manifests": [*entries, other]})
        return ""

    def said(self, text: str) -> list[str]:
        return [line for line in self.asked if text in line]


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Registry:
    played = Registry()
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(time, "sleep", played.waited.append)
    monkeypatch.setattr(scan, "LIST", tmp_path / "trivy")
    monkeypatch.setattr(release, "output", played.output)
    monkeypatch.setattr(release, "pull", lambda _: None)
    monkeypatch.setattr(release, "head", lambda: COMMIT)
    monkeypatch.setattr(
        release, "built_images", lambda: ["log-anomaly-platform/detector:local", "x/mlflow:3.18.1"]
    )
    monkeypatch.setattr(
        release, "trivy_on_image", lambda *_: ended(out=json.dumps(played.contents))
    )
    return played


# ---------------------------------------------------------------- one processor's images
def test_each_image_is_pushed_for_its_processor_with_a_signed_list_of_its_contents(
    registry: Registry,
) -> None:
    assert release.main(["push"]) == 0
    assert {line.split()[-1] for line in registry.said("docker push")} == {
        f"{REGISTRY}/detector:{COMMIT}-amd64",
        f"{REGISTRY}/mlflow:{COMMIT}-amd64",
    }
    signed = registry.said(" attest ")
    assert {line.split()[-1] for line in signed} == {
        f"{REGISTRY}/detector@{AMD}",
        f"{REGISTRY}/mlflow@{AMD}",
    }
    assert all("--type cyclonedx" in line for line in signed)
    # The list names the published image, not the file it was read from.
    names = {told["metadata"]["component"]["name"] for told in registry.attested}
    assert names == {line.split()[-1] for line in signed}


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"processor": "riscv64"}, "no image is published for riscv64"),
        ({"pushed": "done\n"}, "did not say what it pushed"),
        ({"contents": {"metadata": {}, "components": []}}, "recognised nothing"),
    ],
)
def test_a_push_that_is_not_whole_stops(
    registry: Registry, change: dict[str, Any], why: str
) -> None:
    vars(registry).update(change)
    with pytest.raises(SystemExit, match=why):
        release.main(["push"])
    assert registry.said(" attest ") == []


# ---------------------------------------------------------------- a registry that fails for a moment
UPLOADS = [
    (["push"], "docker push"),
    (["publish"], "imagetools create"),
    (["version", "v0.1.0"], "imagetools create"),
]


@pytest.fixture
def listed(registry: Registry, monkeypatch: pytest.MonkeyPatch) -> Registry:
    monkeypatch.setattr(release, "listed", lambda: listing(COMMIT))
    monkeypatch.setattr(release, "record", lambda _: None)
    return registry


@pytest.mark.parametrize(("step", "upload"), UPLOADS)
def test_an_upload_that_fails_is_tried_twice_more(
    listed: Registry, capsys: pytest.CaptureFixture[str], step: list[str], upload: str
) -> None:
    listed.failing = (upload, 2)
    assert release.main(step) == 0
    tries = [line for line in listed.said(upload) if "/detector" in line]
    assert len(tries) == 3
    assert len(set(tries)) == 1
    assert listed.waited == [15, 60]
    assert capsys.readouterr().err.count("blob unknown to registry") == 2


@pytest.mark.parametrize(("step", "upload"), UPLOADS)
def test_an_upload_that_fails_three_times_stops_the_release(
    listed: Registry, monkeypatch: pytest.MonkeyPatch, step: list[str], upload: str
) -> None:
    listed.failing = (upload, 3)
    monkeypatch.setattr(release, "record", lambda _: pytest.fail("it was listed"))
    with pytest.raises(SystemExit, match="blob unknown to registry"):
        release.main(step)
    assert [line for line in listed.asked if "cosign" in line and "/detector" in line] == []


@pytest.mark.parametrize(("step", "signing"), [("push", " attest "), ("publish", " sign ")])
def test_nothing_is_signed_twice(listed: Registry, step: str, signing: str) -> None:
    listed.failing = (signing, 1)
    with pytest.raises(SystemExit, match="blob unknown to registry"):
        release.main([step])
    assert len([line for line in listed.said(signing) if "/detector" in line]) == 1
    assert listed.waited == []


# ---------------------------------------------------------------- the release
def test_the_joined_image_is_signed_and_verified_before_it_is_listed(
    registry: Registry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    listings: list[dict[str, Any]] = []
    asked_before: list[str] = []

    def record(listing: dict[str, Any]) -> None:
        asked_before.extend(registry.asked)
        listings.append(listing)

    monkeypatch.setattr(release, "record", record)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "page.md"))
    assert release.main(["publish"]) == 0
    (listing,) = listings
    assert listing["commit"] == COMMIT
    assert listing["images"] == {
        "detector": DETECTOR,
        "mlflow": f"{REGISTRY}/mlflow:{COMMIT}@{JOINED}",
    }
    (joined,) = [line for line in registry.said("imagetools create") if "/detector" in line]
    assert joined.endswith(f"{REGISTRY}/detector:{COMMIT}-amd64 {REGISTRY}/detector:{COMMIT}-arm64")
    assert any(line.endswith(f"sign --yes {DETECTOR}") for line in registry.asked)
    verified = [line for line in asked_before if " verify " in line]
    assert any(line.endswith(DETECTOR) for line in verified)
    assert f"`{DETECTOR}`" in (tmp_path / "page.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("unsigned", [DETECTOR, f"{REGISTRY}/detector@{ARM}"])
def test_nothing_is_listed_when_one_image_does_not_verify(
    registry: Registry, monkeypatch: pytest.MonkeyPatch, unsigned: str
) -> None:
    """The joined one's signature, or one processor's list of contents."""
    registry.unsigned = unsigned
    monkeypatch.setattr(release, "record", lambda _: pytest.fail("it was listed"))
    with pytest.raises(SystemExit, match="no matching signatures"):
        release.main(["publish"])


def test_only_our_workflow_on_main_may_have_signed(registry: Registry) -> None:
    release.check({"detector": DETECTOR})
    verified = registry.said(" verify")
    assert len(verified) == 1 + len(PROCESSORS)
    for line in verified:
        assert (
            "--certificate-identity https://github.com/surya-8143/log-anomaly-platform/"
            ".github/workflows/release.yml@refs/heads/main " in line
        )
        assert "--certificate-oidc-issuer https://token.actions.githubusercontent.com " in line


@pytest.mark.parametrize(
    ("image", "platforms", "why"),
    [
        (DETECTOR.replace("detector", "mlflow"), {"amd64": AMD, "arm64": ARM}, "another image"),
        (DETECTOR.replace("surya-8143", "someone"), {"amd64": AMD, "arm64": ARM}, "another image"),
        (DETECTOR.replace("1" * 64, "9" * 64), {"amd64": AMD, "arm64": ARM}, "another image"),
        (DETECTOR, {"amd64": AMD}, r"is for \['amd64'\]"),
    ],
)
def test_a_listed_image_must_be_that_services_for_every_processor(
    registry: Registry, image: str, platforms: dict[str, str], why: str
) -> None:
    registry.platforms = platforms
    with pytest.raises(SystemExit, match=why):
        release.check({"detector": image})
    assert registry.said(" verify") == []


# ---------------------------------------------------------------- the list's branch
@pytest.fixture
def git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., str]:
    """A clone, in this repository's place, of a remote with one commit on main."""
    monkeypatch.setattr(scan, "ROOT", tmp_path)
    scan.output("git", "init", "--quiet", "--bare", "--initial-branch=main", "github")
    scan.output("git", "clone", "--quiet", "github", "here")
    monkeypatch.setattr(scan, "ROOT", tmp_path / "here")

    def git(*args: str) -> str:
        return scan.output("git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args)

    write(tmp_path / "here/deploy/argocd/Chart.yaml", "name: argocd")
    git("add", ".")
    git("commit", "--quiet", "--message", "first")
    git("push", "--quiet", "origin", "HEAD:main")
    return git


def write(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def listing(commit: str) -> dict[str, Any]:
    images = {"detector": f"{REGISTRY}/detector:{commit}@{JOINED}"}
    return {"commit": commit, "built": "2026-12-24T12:00:00+00:00", "images": images}


def test_the_list_is_a_branch_of_its_own_with_a_commit_for_each_release(
    git: Callable[..., str],
) -> None:
    for commit in ("a" * 40, "b" * 40):
        release.record(listing(commit))
        assert release.listed() == listing(commit)
    history = git("log", "--format=%s|%an", "FETCH_HEAD").splitlines()
    assert history[0] == f"deploy: images of {'b' * 12}|github-actions[bot]"
    git("fetch", "--quiet", "--unshallow", "origin", "deploy")
    assert len(git("log", "--format=%H", "FETCH_HEAD").splitlines()) == 2
    there = git("ls-tree", "-r", "--name-only", "FETCH_HEAD").split()
    assert there == ["README.md", "argocd/Chart.yaml", "images.json"]
    # Nothing of it is here or on main.
    assert git("status", "--porcelain") == ""
    assert git("ls-tree", "--name-only", "origin/main").split() == ["deploy"]


def test_argo_cd_gets_what_was_in_the_released_commit(git: Callable[..., str]) -> None:
    file = scan.ROOT / "deploy/argocd/Chart.yaml"
    write(file, "name: argocd # newer")
    git("commit", "--quiet", "--all", "--message", "second")
    write(file, "name: argocd # not committed")

    release.record(listing("a" * 40))

    git("fetch", "--quiet", "origin", "deploy")
    assert git("show", "FETCH_HEAD:argocd/Chart.yaml") == "name: argocd # newer"


def test_the_commit_to_build_again_is_the_listed_one(
    git: Callable[..., str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    release.record(listing("a" * 40))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    assert release.main(["commit"]) == 0
    assert (tmp_path / "outputs").read_text(encoding="utf-8") == f"commit={'a' * 40}\n"


@pytest.mark.usefixtures("git")
def test_before_the_first_release_there_is_nothing_to_build_again() -> None:
    with pytest.raises(SystemExit, match="nothing is published yet"):
        release.main(["commit"])


def test_a_remote_out_of_reach_is_not_a_missing_branch(
    git: Callable[..., str],
) -> None:
    """Else the branch would begin anew, without its history."""
    git("remote", "set-url", "origin", "nowhere")
    with pytest.raises(SystemExit, match="git cannot reach GitHub"):
        release.record(listing("a" * 40))


# ---------------------------------------------------------------- a version, and anyone's check
def test_a_version_is_one_more_tag_on_the_listed_images(
    registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release, "listed", lambda: listing(COMMIT))
    assert release.main(["version", "v0.1.0"]) == 0
    (tagged,) = registry.said("imagetools create")
    assert tagged.endswith(f"--tag {REGISTRY}/detector:v0.1.0 {DETECTOR}")


@pytest.mark.parametrize(
    ("name", "commit", "digest", "why"),
    [
        ("latest", COMMIT, JOINED, "not a version"),
        ("v0.1.0", "d" * 40, JOINED, "not of this commit"),
        ("v0.1.0", COMMIT, AMD, "is not the listed image"),
    ],
)
def test_a_version_names_exactly_the_images_of_its_commit(
    registry: Registry,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    commit: str,
    digest: str,
    why: str,
) -> None:
    registry.digest = digest
    monkeypatch.setattr(release, "listed", lambda: listing(commit))
    with pytest.raises(SystemExit, match=why):
        release.main(["version", name])


def test_anyone_can_verify_what_is_listed(
    registry: Registry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(release, "listed", lambda: listing(COMMIT))
    assert release.main(["verify"]) == 0
    assert "1 images of cccccccccccc" in capsys.readouterr().out
    asked = " ".join(registry.said(" verify"))
    assert "/login" not in asked
    assert "ACTIONS_ID_TOKEN" not in asked


def test_the_contents_are_those_of_the_signed_list(
    registry: Registry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parts = [
        {"type": "library", "name": "numpy", "version": "2.5.5"},
        {"type": "library", "name": "libc6", "version": "2.36"},
        {"type": "library", "name": "libc6", "version": "2.36"},
        {"type": "operating-system", "name": "debian", "version": "12.15"},
    ]
    payload = base64.b64encode(json.dumps({"predicate": {"components": parts}}).encode())
    registry.signed = json.dumps({"payload": payload.decode()}) + "\n"
    monkeypatch.setattr(release, "listed", lambda: listing(COMMIT))
    assert release.main(["contents", "detector"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "libc6 2.36",
        "numpy 2.5.5",
        f"2 packages in {DETECTOR}",
    ]
    (asked,) = registry.said(" verify-attestation ")
    assert "/release.yml@refs/heads/main " in asked
    assert asked.endswith(f"/detector@{AMD}")
    with pytest.raises(SystemExit, match="nothing is not one of detector"):
        release.main(["contents", "nothing"])


def test_in_ci_cosign_gets_the_login_and_never_shows_the_token(
    registry: Registry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "a-value-that-must-not-show")
    release.cosign("sign", DETECTOR)
    (asked,) = registry.asked
    assert f"{tmp_path.as_posix()}:/login:ro" in asked
    assert "--env ACTIONS_ID_TOKEN_REQUEST_TOKEN --env ACTIONS_ID_TOKEN_REQUEST_URL" in asked
    assert "must-not-show" not in asked


def test_cosign_is_pinned_by_digest() -> None:
    assert re.fullmatch(r"ghcr\.io/[\w./-]+:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", COSIGN)
