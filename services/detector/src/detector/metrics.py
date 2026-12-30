"""The detector's Prometheus metrics, served on :METRICS_PORT/metrics (ADR 0037).

The counters follow the core's own counts (``detect.Stats``): after each batch,
:class:`Recorder` adds what changed since the batch before. Lines per second is
``rate(detector_lines_total[1m])``; how far behind real time the verdicts are is
``time() - detector_watermark_timestamp_seconds``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace

from prometheus_client import Counter, Gauge, Histogram

from detector.detect import Detector, Stats, WindowScore
from detector.drift import Drift
from detector.models import Models

LINES = Counter("detector_lines_total", "Lines read from logs.parsed, repeats included")
DUPLICATES = Counter(
    "detector_duplicate_lines_total", "Lines dropped: a line with the same event ID was taken"
)
WARMUP_LINES = Counter(
    "detector_warmup_lines_total", "Lines in the first window after a start, which is not judged"
)
LATE_LINES = Counter(
    "detector_late_lines_total",
    "Lines that came after their window was scored (window) or their trace judged (trace)",
    ["what"],
)
INVALID_MESSAGES = Counter(
    "detector_invalid_messages_total",
    "Messages of logs.parsed skipped because they break their contract (a bug upstream)",
)
PROGRESS_MARKERS = Counter(
    "detector_progress_markers_total",
    "log-ingestor's progress markers read from logs.parsed (ADR 0039)",
)
WINDOWS_SCORED = Counter("detector_windows_scored_total", "Service-minutes scored, alerting or not")
SILENT_MINUTES = Counter(
    "detector_silent_minutes_total", "Minutes in which no service wrote anything: not scored"
)
TRACES_CHECKED = Counter("detector_traces_checked_total", "Finished traces looked up")
TRACES_SKIPPED = Counter(
    "detector_traces_skipped_total", "Traces with a line in the warm-up: not judged"
)
ANOMALIES = Counter(
    "detector_anomalies_total", "Anomalies found, by kind (window, trace)", ["kind"]
)
PUBLISHED = Counter(
    "detector_anomalies_published_total",
    "Anomalies the anomalies topic confirmed (one left unsent by a crash is sent again)",
)
WINDOW_SCORE = Gauge(
    "detector_window_score", "The score of each service's latest scored minute", ["service"]
)
WINDOW_THRESHOLD = Gauge(
    "detector_window_threshold", "Each service's threshold in the window model", ["service"]
)
# None of a service until enough minutes were scored (drift.py), so no 0 that is not true.
DRIFT_LINES = Gauge(
    "detector_drift_lines",
    "How far the mix of a service's lines, over an hour, is from its model's training data"
    " (0: the same, 1: nothing in common)",
    ["service"],
)
DRIFT_SCORES = Gauge(
    "detector_drift_scores",
    "How far a service's scores, over six hours, are from its model's scores of normal minutes"
    " (0: the same, 1: nothing in common)",
    ["service"],
)
WATERMARK = Gauge(
    "detector_watermark_timestamp_seconds",
    "The detector's clock, the watermark (Unix time): every verdict up to it is made",
)
OPEN_WINDOWS = Gauge("detector_open_windows", "Windows not closed yet")
OPEN_TRACES = Gauge("detector_open_traces", "Traces not finished yet")
CONSUMER_LAG = Gauge(
    "detector_consumer_lag_messages",
    "Messages in logs.parsed (lines and progress markers) not marked as read yet, per partition",
    ["partition"],
)
MODEL_VERSION = Gauge(
    "detector_model_version",
    "The registry version of each model running (none: loaded from a folder)",
    ["model"],
)
MODEL_RELOADS = Counter(
    "detector_model_reloads_total", "New versions swapped in while running", ["model"]
)
VERSIONS_REFUSED = Counter(
    "detector_model_versions_refused_total",
    "Versions the alias pointed at whose files failed their checks (the one loaded last stays)",
    ["model"],
)
REGISTRY_ERRORS = Counter(
    "detector_registry_errors_total",
    "Registry calls that failed (unreachable, or a download cut short): asked again later",
)
CHALLENGER_VERSION = Gauge(
    "detector_challenger_version",
    "The registry version on trial beside each model's champion (none: no trial)",
    ["model"],
)
SHADOW_MINUTES = Counter(
    "detector_shadow_minutes_total",
    "Minutes that a challenger judged beside its champion",
    ["model"],
)
SHADOW_ALERTS = Counter(
    "detector_shadow_alerting_minutes_total",
    "Those of them that alerted (champion) or would have (challenger)",
    ["model", "by"],
)
BATCH_SECONDS = Histogram(
    "detector_batch_seconds",
    "Time for one batch: judge, store, send the anomalies, mark as read",
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

# Each counter and the field of Stats it follows.
_COUNTS = (
    (LINES, "lines"),
    (DUPLICATES, "duplicates"),
    (WARMUP_LINES, "warmup_lines"),
    (LATE_LINES.labels(what="window"), "late_lines"),
    (LATE_LINES.labels(what="trace"), "late_trace_lines"),
    (WINDOWS_SCORED, "windows_scored"),
    (SILENT_MINUTES, "windows_silent"),
    (TRACES_CHECKED, "traces_checked"),
    (TRACES_SKIPPED, "traces_skipped"),
    (ANOMALIES.labels(kind="window"), "windows_alerting"),
    (ANOMALIES.labels(kind="trace"), "traces_alerting"),
)


def running(models: Models) -> None:
    """The thresholds and versions of the models running."""
    for service, model in models.windows.services.items():
        WINDOW_THRESHOLD.labels(service=service).set(model.threshold)
    for name, version in (("shop_windows", models.window_version),
                          ("shop_traces", models.trace_version)):  # fmt: skip
        if version is not None:
            MODEL_VERSION.labels(model=name).set(version)


def scores(scored: Iterable[WindowScore]) -> None:
    for score in scored:
        WINDOW_SCORE.labels(service=score.service).set(score.score)


def drift(now: Mapping[str, Drift]) -> None:
    for service, how in now.items():
        for gauge, value in ((DRIFT_LINES, how.lines), (DRIFT_SCORES, how.scores)):
            if value is None:
                gauge.remove(service)
            else:
                gauge.labels(service=service).set(value)


class Recorder:
    """Turns the core's counts into Prometheus counters."""

    def __init__(self) -> None:
        self._last = Stats()

    def update(self, detector: Detector) -> None:
        stats = detector.stats
        last, self._last = self._last, replace(stats)
        for counter, name in _COUNTS:
            counter.inc(getattr(stats, name) - getattr(last, name))
        windows, traces = detector.pending()
        OPEN_WINDOWS.set(windows)
        OPEN_TRACES.set(traces)
        if detector.watermark is not None:
            WATERMARK.set(detector.watermark.timestamp())
