"""What the root conftest.py does for every test (docs/testing.md): its layer, and an
environment without the settings of the user's own stack."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LAYERS = {"unit", "integration", "contract", "e2e", "perf"}


def test_every_test_has_one_layer_and_docker_is_never_a_unit_tests(
    request: pytest.FixtureRequest,
) -> None:
    """Every test of this run: of the whole repository, in CI."""
    for item in request.session.items:
        layers = LAYERS & {mark.name for mark in item.iter_markers()}
        assert len(layers) == 1, f"{item.nodeid}: {layers}"
        if "docker" in getattr(item, "fixturenames", ()):
            assert layers != {"unit"}, item.nodeid


MADE = """
import pytest

@pytest.fixture
def database(docker): ...

def test_alone(): ...
def test_with_docker(docker): ...
def test_with_a_database(database): ...

@pytest.mark.contract
def test_a_contract(database): ...

@pytest.mark.e2e
def test_the_stack(docker): ...
"""


@pytest.mark.parametrize(
    ("layer", "chosen"),
    [
        ("unit", ["test_alone"]),
        ("integration", ["test_with_docker", "test_with_a_database"]),
        ("contract", ["test_a_contract"]),
        ("e2e", ["test_the_stack"]),
    ],
)
def test_a_layer_is_chosen_by_its_marker(tmp_path: Path, layer: str, chosen: list[str]) -> None:
    """The repository's own conftest.py, on tests made for each case: a mark wins over
    Docker, and Docker counts through a fixture of a fixture too."""
    run = run_made(tmp_path, MADE, "--collect-only", "-q", "-m", layer)
    found = [line.split("::")[1] for line in run.stdout.splitlines() if "::" in line]
    assert found == chosen, run.stdout + run.stderr


def test_no_test_sees_the_settings_of_the_users_stack(tmp_path: Path) -> None:
    """`task` puts .env into the environment. Every setting .env.example lists is given a
    made-up value here: a test sees only the tools' own."""
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    listed = re.findall(r"^#? ?([A-Z][A-Z0-9_]+)=", example, re.MULTILINE)
    seen = tmp_path / "seen.txt"
    made = f"""
import os
from pathlib import Path

def test_what_it_sees():
    seen = [name for name in {listed} if os.environ.get(name) == "made-up"]
    Path({str(seen)!r}).write_text(" ".join(sorted(seen)), encoding="utf-8")
"""
    env = {**os.environ, **dict.fromkeys(listed, "made-up")}

    run = run_made(tmp_path, made, "-q", env=env)

    assert run.returncode == 0, run.stdout + run.stderr
    assert {"DISCORD_WEBHOOK_URL", "FAULT_TOKEN", "JWT_SECRET"} <= set(listed)
    assert seen.read_text(encoding="utf-8").split() == TOOLS


# .env.example's settings that are not the stack's: where the tools keep their files (on D:)
# and that they send no usage data. A new setting that is not a tool's must not reach a test.
TOOLS = [
    "DO_NOT_TRACK",
    "DVC_NO_ANALYTICS",
    "IPYTHONDIR",
    "JUPYTER_CONFIG_DIR",
    "JUPYTER_DATA_DIR",
    "JUPYTER_RUNTIME_DIR",
    "MLFLOW_DISABLE_TELEMETRY",
    "NPM_CONFIG_CACHE",
    "UV_CACHE_DIR",
]


def run_made(
    folder: Path, tests: str, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """pytest on the given tests, with the repository's conftest.py and nothing else of it."""
    shutil.copy(ROOT / "conftest.py", folder)
    shutil.copy(ROOT / "docker-compose.yml", folder)
    (folder / "test_made.py").write_text(tests, encoding="utf-8")
    (folder / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    return subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
        [sys.executable, "-m", "pytest", *args, str(folder)],
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
