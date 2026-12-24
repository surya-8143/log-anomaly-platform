"""detector: the shop's live models applied to logs.parsed (ADR 0035)."""

import os

# ONNX Runtime reports its usage to Microsoft unless this is set before it is loaded; its own
# disable_telemetry_events() comes too late for the first report (ADR 0006).
os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
