"""Shared test setup: Hypothesis profiles.

- ``dev`` (default): new random examples each run, so local runs keep exploring.
- ``ci`` (``HYPOTHESIS_PROFILE=ci``, set in the CI workflow): more examples, and the
  same ones every run, so a required check never fails by chance.

No deadline in either: timings on a laptop or a shared CI runner vary too much.
"""

from __future__ import annotations

import os

from hypothesis import settings

settings.register_profile("dev", max_examples=100, deadline=None)
settings.register_profile("ci", max_examples=300, deadline=None, derandomize=True)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))
