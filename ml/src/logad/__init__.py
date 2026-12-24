"""logad: log anomaly detection (parsing, sessionizing, features, models, evaluation)."""

import os
from importlib.metadata import version

__version__ = version("logad")

# ONNX Runtime reports its usage to Microsoft unless this is set before it is loaded; its own
# disable_telemetry_events() comes too late for the first report (ADR 0006).
os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
