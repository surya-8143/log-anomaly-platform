import re

import py_common


def test_version_is_semver() -> None:
    """The package is installed in the workspace and reports a MAJOR.MINOR.PATCH version."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", py_common.__version__)
