"""What our containers may do, in every service that runs one of our images (ADR 0087)."""

import re
from typing import Any

import pytest
import yaml

from deploy_testing import ROOT

SERVICES: dict[str, dict[str, Any]] = yaml.safe_load(
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
)["services"]
OURS = {
    name: service
    for name, service in SERVICES.items()
    if "build" in service or service["image"].startswith("log-anomaly-platform/")
}


def dockerfile(build: str | dict[str, str]) -> str:
    """`build: folder`, or its long form."""
    return f"{build}/Dockerfile" if isinstance(build, str) else build["dockerfile"]


DOCKERFILES = sorted(
    {dockerfile(service["build"]) for service in OURS.values() if "build" in service}
)


@pytest.mark.parametrize("name", OURS)
def test_a_container_of_ours_can_change_nothing_but_its_data(name: str) -> None:
    service = OURS[name]
    assert service.get("read_only") is True
    assert service.get("tmpfs") == ["/tmp"]  # noqa: S108 (in the container)
    assert service.get("cap_drop") == ["ALL"]
    assert service.get("security_opt") == ["no-new-privileges:true"]
    assert not {"cap_add", "privileged", "user", "network_mode", "pid", "ipc"} & set(service)


def test_only_the_chaos_controller_reaches_docker() -> None:
    reaching = {name for name, service in SERVICES.items() if "docker.sock" in str(service)}
    assert reaching == {"chaos-controller"}


def test_nothing_is_published_beyond_this_machine() -> None:
    """Without an address in front, a port is open to the whole network, past the firewall."""
    published = [port for service in SERVICES.values() for port in service.get("ports", [])]
    assert published
    assert [port for port in published if not port.startswith("127.0.0.1:")] == []


def test_our_images_are_all_looked_at() -> None:
    assert len(DOCKERFILES) == 11
    found = {
        path.relative_to(ROOT).as_posix()
        for folder in ("services", "dashboard", "deploy", "ml")
        for path in (ROOT / folder).rglob("Dockerfile*")
        if "node_modules" not in path.parts
    }
    assert found == set(DOCKERFILES)


def test_a_retrained_model_can_say_which_code_trained_it() -> None:
    """The image has no git to ask, so the release tells it the commit that it builds."""
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    (build,) = [
        step for step in release["jobs"]["build"]["steps"] if " build" in step.get("run", "")
    ]
    assert build["env"]["GIT_COMMIT"] == "${{ needs.commit.outputs.commit }}"
    assert OURS["retraining"]["build"]["args"] == {"GIT_COMMIT": "${GIT_COMMIT:-}"}
    text = (ROOT / "ml/Dockerfile").read_text(encoding="utf-8")
    assert "\nARG GIT_COMMIT=\nENV GIT_COMMIT=$GIT_COMMIT\n" in text


@pytest.mark.parametrize("path", DOCKERFILES)
def test_an_image_ends_as_a_numbered_user_that_is_not_root(path: str) -> None:
    """Kubernetes, told to run nothing as root, refuses an image whose user is a name."""
    last = re.split(r"^FROM ", (ROOT / path).read_text(encoding="utf-8"), flags=re.M)[-1]
    users = re.findall(r"^USER (.+)$", last, flags=re.M)
    assert users, "the image runs as root"
    assert re.fullmatch(r"[1-9]\d*(:[1-9]\d*)?", users[-1])
