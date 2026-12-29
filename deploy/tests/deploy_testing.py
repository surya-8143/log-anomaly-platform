"""Test helpers for deploy/: the images Compose names, and commands run in containers.

Imported by name from the tests (the root pyproject adds this folder to pytest's path).
"""

import shutil
import subprocess
from pathlib import Path

import yaml
from testcontainers.core.container import DockerContainer

ROOT = Path(__file__).resolve().parents[2]
HELM = ROOT / "deploy/helm"
RELEASES = ["collector", "observability", "platform", "shop"]  # and their namespaces
CREATE_TOPICS = "sh /scripts/create-topics.sh"  # deploy/redpanda, mounted as in Compose


def compose_image(service: str) -> str:
    """The image Compose runs for a service, so the tests and the stack use the same one."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    return str(compose["services"][service]["image"])


def run(container: DockerContainer, command: str) -> tuple[int, str]:
    """Run a shell command in the container; its exit code and output (stdout and stderr)."""
    result = container.exec(["sh", "-c", command])
    assert result.exit_code is not None  # exec waits for the command to end
    return result.exit_code, result.output.decode()


def ok(container: DockerContainer, command: str) -> str:
    """Run a shell command in the container that must succeed; its output."""
    code, output = run(container, command)
    assert code == 0, output
    return output


def helm(*args: str) -> subprocess.CompletedProcess[str]:
    program = shutil.which("helm")
    assert program, "this test needs helm (https://helm.sh)"
    return subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
        [program, *args], capture_output=True, encoding="utf-8", check=False
    )
