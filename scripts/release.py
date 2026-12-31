"""The published images (ADR 0085): what release.yml does after CI passed on main.

    python scripts/release.py push             the images built here, for this machine's processor
    python scripts/release.py publish          join the processors' images, sign and list them
    python scripts/release.py version v1.2.3   name the listed images by a version too
    python scripts/release.py commit           the commit that the listed images were built from
    python scripts/release.py verify           whether the listed images are really ours
    python scripts/release.py contents <service>   the packages in a listed image

An image is ghcr.io/surya-8143/log-anomaly-platform/<service>:<commit>, for amd64 and arm64.
The tag says which code it is; the digest, which build: a weekly rebuild takes the updates of
the Linux packages and moves the tag. So the list, which is what gets deployed, names both. It
is images.json on the branch `deploy`, a commit for each release.

The signatures are cosign's, without a key: GitHub tells Sigstore which workflow is running, and
that is what the signature says. `verify` and `contents` accept only release.yml on main. They
need no account, on any machine with Docker.

Only the standard library, and nothing installed: CI runs this without uv.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import scan
from scan import built_images, contained, output, pull, run, short, trivy_on_image, volume

REPOSITORY = "surya-8143/log-anomaly-platform"
REGISTRY = f"ghcr.io/{REPOSITORY}"
PROCESSORS = ("amd64", "arm64")  # the laptop's, and the free Oracle server's (Phase 11)

# Who may have signed an image: this workflow, on main, told by GitHub.
SIGNER = (
    "--certificate-identity",
    f"https://github.com/{REPOSITORY}/.github/workflows/release.yml@refs/heads/main",
    "--certificate-oidc-issuer",
    "https://token.actions.githubusercontent.com",
)
# Pinned by digest, for both processors, as the scanners are (ADR 0084). Moved by hand.
COSIGN = (
    "ghcr.io/sigstore/cosign/cosign:v3.1.7"
    "@sha256:14c59b6bf8c81a92558aef3628978860e0ca4997797cff8d1bb363d61266134d"
)

BRANCH = "deploy"
LIST = "images.json"
ARGO = "argocd"  # what Argo CD reads there (ADR 0099): deploy/argocd, as it was in that commit
ABOUT = f"""# What is deployed

`{LIST}` names the images that `release.yml` published last, and the commit of `main` they were
built from. `{ARGO}` is what Argo CD installs with them, from the same commit. The workflow
writes this branch: one commit for each release, nothing else.

To go back to an earlier release, revert the commit here. The next merge to `main` publishes
new images and lists those.

How it works: [ADR 0085](https://github.com/{REPOSITORY}/blob/main/docs/adr/0085-signed-images.md),
[ADR 0099](https://github.com/{REPOSITORY}/blob/main/docs/adr/0099-argo-cd.md).
"""
BOT = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")
AT_ONCE = 4  # images handled at the same time
WAITS = (15, 60)  # seconds before an upload's second and third try


def for_each[T](do: Callable[[str], T], names: Sequence[str]) -> dict[str, T]:
    with ThreadPoolExecutor(AT_ONCE) as pool:
        return dict(zip(names, pool.map(do, names), strict=True))


def head() -> str:
    return output("git", "rev-parse", "HEAD").strip()


def upload(*command: str) -> str:
    """What puts an image or a tag into the registry, which sometimes fails for a moment. Done
    again, it changes nothing that is there already; signing would add a second signature."""
    for wait in WAITS:
        try:
            return output(*command)
        except SystemExit as failed:
            print(f"{command[-1]}: {failed}\nAgain in {wait} s.", file=sys.stderr, flush=True)
            time.sleep(wait)
    return output(*command)


def services() -> dict[str, str]:
    """The images that Compose builds, by the name each is published under."""
    return {short(image): image for image in built_images()}


# ---------------------------------------------------------------- cosign
def cosign(*args: str, folder: Path | None = None) -> str:
    """What cosign says. In CI it may ask GitHub who is running, and is signed in to the
    registry; elsewhere it is nobody. `folder` is its /in."""
    options = ["--env", "HOME=/tmp"]
    if folder:
        options += volume(folder, "/in")
    if os.environ.get("GITHUB_ACTIONS"):
        login = Path(os.environ.get("DOCKER_CONFIG") or Path.home() / ".docker")
        options += [*volume(login, "/login"), "--env", "DOCKER_CONFIG=/login"]
        # By name: their values stay out of the command.
        options += ["--env", "ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
        options += ["--env", "ACTIONS_ID_TOKEN_REQUEST_URL"]
    return output(*contained(COSIGN, *args, options=options, network=True))


# ---------------------------------------------------------------- one processor's images
def push() -> None:
    images = services()
    pull(COSIGN)
    pull(scan.TRIVY)
    processor = output("docker", "version", "--format", "{{.Server.Arch}}").strip()
    if processor not in PROCESSORS:
        raise SystemExit(f"no image is published for {processor}")
    tag = f"{head()}-{processor}"

    def one(service: str) -> str:
        name = f"{REGISTRY}/{service}"
        output("docker", "tag", images[service], f"{name}:{tag}")
        pushed = upload("docker", "push", f"{name}:{tag}")
        digest = re.search(r"digest: (sha256:[0-9a-f]{64})", pushed)
        if digest is None:
            raise SystemExit(f"Docker did not say what it pushed for {service}")
        attach_contents(images[service], f"{name}@{digest[1]}")
        return digest[1]

    for service, digest in for_each(one, list(images)).items():
        print(f"{service}:{tag} {digest}")


def attach_contents(image: str, published: str) -> None:
    """Its SBOM: every package in the image with its version, signed and kept beside it."""
    told = trivy_on_image(image, "--format", "cyclonedx", "--cache-dir", "cache", "--offline-scan")
    if told.returncode != 0:
        raise SystemExit(f"Trivy could not list what is in {image}: {told.stderr.strip()}")
    contents = json.loads(told.stdout)
    if not contents.get("components"):
        raise SystemExit(f"Trivy recognised nothing in {image}")
    contents["metadata"]["component"]["name"] = published  # not the archive it was read from
    scan.LIST.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="release-", dir=scan.LIST) as made:
        (Path(made) / "contents.json").write_text(json.dumps(contents), encoding="utf-8")
        told_by = ("--type", "cyclonedx", "--predicate", "/in/contents.json")
        cosign("attest", "--yes", *told_by, published, folder=Path(made))


# ---------------------------------------------------------------- the release
def publish() -> None:
    commit = head()
    pull(COSIGN)

    def one(service: str) -> str:
        name = f"{REGISTRY}/{service}:{commit}"
        each = [f"{name}-{processor}" for processor in PROCESSORS]
        upload("docker", "buildx", "imagetools", "create", "--tag", name, *each)
        published = f"{name}@{inspect(name)[0]}"
        cosign("sign", "--yes", published)
        return published

    images = for_each(one, list(services()))
    check(images)
    listing = {
        "commit": commit,
        "built": datetime.now(UTC).isoformat(timespec="seconds"),
        "run": f"https://github.com/{REPOSITORY}/actions/runs/{os.environ.get('GITHUB_RUN_ID')}",
        "images": images,
    }
    record(listing)
    show(listing)


def inspect(name: str) -> tuple[str, dict[str, str]]:
    """An image's digest in the registry, and those of its processors' images."""
    told = json.loads(
        output("docker", "buildx", "imagetools", "inspect", name, "--format", "{{json .Manifest}}")
    )
    each = {
        one["platform"]["architecture"]: one["digest"]
        for one in told.get("manifests") or []
        if one["platform"]["os"] == "linux"
    }
    return told["digest"], each


def check(images: dict[str, str]) -> None:
    """Fails unless each image is signed by our workflow, and has its contents listed, signed
    likewise, for every processor."""

    def one(service: str) -> None:
        published = images[service]
        digest, each = inspect(published)
        if not published.startswith(f"{REGISTRY}/{service}:") or not published.endswith(digest):
            raise SystemExit(f"{service} is listed as another image: {published}")
        if set(each) != set(PROCESSORS):
            raise SystemExit(f"{service} is for {sorted(each)}, not {list(PROCESSORS)}")
        cosign("verify", *SIGNER, published)
        for of_processor in each.values():
            signed_contents(service, of_processor)

    for_each(one, list(images))


def signed_contents(service: str, digest: str) -> str:
    """One processor's image's SBOM as cosign gives it, once it has verified who signed it."""
    image = f"{REGISTRY}/{service}@{digest}"
    return cosign("verify-attestation", "--type", "cyclonedx", *SIGNER, image)


def record(listing: dict[str, Any]) -> None:
    """Commit the list to its branch, with what Argo CD needs of this commit, and without
    touching the files here. The first time, the branch begins with it."""
    there = run("git", "ls-remote", "--exit-code", "origin", f"refs/heads/{BRANCH}")
    if there.returncode not in (0, 2):  # 2: there is none
        raise SystemExit(f"git cannot reach GitHub: {there.stderr.strip()}")
    after = ["-p", there.stdout.split()[0]] if there.returncode == 0 else []
    if after:
        output("git", "fetch", "--quiet", "--depth=1", "origin", BRANCH)
    files = {LIST: json.dumps(listing, indent=2) + "\n", "README.md": ABOUT}
    entries = [f"100644 blob {stored('hash-object', text)}\t{name}" for name, text in files.items()]
    folder = output("git", "rev-parse", f"HEAD:deploy/{ARGO}").strip()  # git has it already
    entries.append(f"040000 tree {folder}\t{ARGO}")
    tree = stored("mktree", "\n".join(entries) + "\n")
    who = ("-c", f"user.name={BOT[0]}", "-c", f"user.email={BOT[1]}")
    message = f"deploy: images of {listing['commit'][:12]}"
    made = output("git", *who, "commit-tree", tree, *after, "-m", message).strip()
    output("git", "push", "--quiet", "origin", f"{made}:refs/heads/{BRANCH}")


def stored(how: str, text: str) -> str:
    """git keeps the text, and says under which name."""
    extra = ("-w", "--stdin") if how == "hash-object" else ()
    done = run("git", how, *extra, sent=text.encode())
    if done.returncode != 0:
        raise SystemExit(f"git {how} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def show(listing: dict[str, Any]) -> None:
    """On the run's page in GitHub Actions, or here."""
    lines = [f"### Published from {listing['commit'][:12]}", ""]
    lines += scan.table(("Service", "Image"), [(k, f"`{v}`") for k, v in listing["images"].items()])
    page = "\n".join([*lines, "", "Check them with `task release:verify`."]) + "\n"
    print(page)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8", newline="\n") as file:
            file.write(page)


# ---------------------------------------------------------------- what is listed
def listed() -> dict[str, Any]:
    fetched = run("git", "fetch", "--quiet", "--depth=1", "origin", BRANCH)
    if fetched.returncode != 0:
        raise SystemExit(f"nothing is published yet, or GitHub is out of reach: {fetched.stderr}")
    listing: dict[str, Any] = json.loads(output("git", "show", f"FETCH_HEAD:{LIST}"))
    return listing


def version(name: str) -> None:
    """The same images under one more tag; the digests, and so the signatures, stay."""
    if not re.fullmatch(r"v\d+\.\d+\.\d+", name):
        raise SystemExit(f"not a version: {name}")
    listing = listed()
    if listing["commit"] != head():
        raise SystemExit(f"the listed images are of {listing['commit']}, not of this commit")

    def one(service: str) -> None:
        image = listing["images"][service]
        again = f"{REGISTRY}/{service}:{name}"
        upload("docker", "buildx", "imagetools", "create", "--tag", again, image)
        if inspect(again)[0] != image.split("@")[1]:
            raise SystemExit(f"{again} is not the listed image")

    for_each(one, list(listing["images"]))
    print(f"{len(listing['images'])} images are {name} too")


def commit() -> None:
    of = listed()["commit"]
    print(of)
    if target := os.environ.get("GITHUB_OUTPUT"):
        with Path(target).open("a", encoding="utf-8", newline="\n") as file:
            file.write(f"commit={of}\n")


def verify() -> None:
    listing = listed()
    pull(COSIGN)
    check(listing["images"])
    print(
        f"{len(listing['images'])} images of {listing['commit'][:12]}, built {listing['built']}:"
        " each was signed by release.yml on main, and has a signed list of its contents."
    )


def contents(service: str) -> None:
    """What is in an image, from amd64's SBOM. arm64's has the same packages, built for it."""
    images = listed()["images"]
    if service not in images:
        raise SystemExit(f"{service} is not one of {', '.join(images)}")
    pull(COSIGN)
    told = signed_contents(service, inspect(images[service])[1][PROCESSORS[0]])
    # A line of JSON for each signature, and the list inside, as base64.
    statement = json.loads(base64.b64decode(json.loads(told.splitlines()[0])["payload"]))
    packages = {
        (one["name"], one.get("version", ""))
        for one in statement["predicate"]["components"]
        if one["type"] == "library"
    }
    for name, number in sorted(packages):
        print(f"{name} {number}")
    print(f"{len(packages)} packages in {images[service]}")


# ---------------------------------------------------------------- the command
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    steps = parser.add_subparsers(dest="step", required=True)
    plain = {"push": push, "publish": publish, "commit": commit, "verify": verify}
    for name in plain:
        steps.add_parser(name)
    steps.add_parser("version").add_argument("name", help="v1.2.3")
    steps.add_parser("contents").add_argument("service", help="detector, dashboard, ...")
    args = parser.parse_args(argv)
    if args.step == "version":
        version(args.name)
    elif args.step == "contents":
        contents(args.service)
    else:
        plain[args.step]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
