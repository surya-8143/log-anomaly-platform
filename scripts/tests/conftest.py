"""For the scripts' tests: none of them writes on the page of the CI run it is part of."""

import pytest


@pytest.fixture(autouse=True)
def off_the_runs_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub Actions names the files of a job's outputs and summary in these. A test that
    looks at one names its own."""
    for variable in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(variable, raising=False)
