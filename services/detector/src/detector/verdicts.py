"""What the detector says about its findings: the `anomalies` message (ADR 0036).

Every scored window is stored (``store.py``), but only an alerting one becomes an
:class:`~py_common.contracts.Anomaly`, and so does every anomalous trace. The message's
shape is ``contracts/anomalies.schema.json`` (ADR 0027).

An anomaly's ID is a hash of what was judged (the kind, the service or trace, the start)
and of the model version that judged it. The same verdict, made again after a restart,
gets the same ID: the database stores it once, and readers of the topic drop the repeat.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from collections import Counter
from datetime import datetime
from typing import Final

from detector.detect import Finding, TraceAnomaly, WindowScore
from py_common.contracts import Anomaly
from py_common.contracts.anomalies import UnseenKey

WINDOW_MODEL: Final = "shop_windows"  # the registered models' names (task 5.3)
TRACE_MODEL: Final = "shop_traces"
KEYS_SHOWN = 100  # a trace's keys in the message, at most
UNSEEN_SHOWN = 3  # keys training never saw, at most


def anomaly_id(
    kind: str, subject: str, start: datetime, model: str, model_version: int | None
) -> str:
    """32 hex characters, the same for the same verdict by the same model version."""
    content = json.dumps([kind, subject, start.isoformat(), model, model_version])
    return hashlib.sha256(content.encode()).hexdigest()[:32]


def anomaly_of(finding: Finding, detected_at: datetime) -> Anomaly | None:
    """The message for a finding, or None for a window that does not alert."""
    if isinstance(finding, WindowScore):
        return _window(finding, detected_at) if finding.alert else None
    return _trace(finding, detected_at)


def _window(score: WindowScore, detected_at: datetime) -> Anomaly:
    return Anomaly(
        anomaly_id=anomaly_id(
            "window", score.service, score.start, WINDOW_MODEL, score.model_version
        ),
        kind="window",
        detected_at=detected_at,
        start=score.start,
        end=score.end,
        services=[score.service],
        trace_id=None,
        score=finite(score.score),
        threshold=finite(score.threshold),
        lines=score.lines,
        errors=score.errors,
        keys=None,
        unseen=[UnseenKey(key=key, lines=n) for key, n in score.unseen[:UNSEEN_SHOWN]],
        model=WINDOW_MODEL,
        model_version=score.model_version,
    )


def _trace(trace: TraceAnomaly, detected_at: datetime) -> Anomaly:
    new = set(trace.new_keys)
    counts = Counter(key for key in trace.keys if key in new)
    unseen = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:UNSEEN_SHOWN]
    return Anomaly(
        anomaly_id=anomaly_id(
            "trace", trace.trace_id, trace.start, TRACE_MODEL, trace.model_version
        ),
        kind="trace",
        detected_at=detected_at,
        start=trace.start,
        end=trace.end,
        services=list(trace.services),
        trace_id=trace.trace_id,
        score=None,
        threshold=None,
        lines=len(trace.keys),
        errors=trace.errors,
        keys=list(trace.keys[:KEYS_SHOWN]),
        unseen=[UnseenKey(key=key, lines=n) for key, n in unseen],
        model=TRACE_MODEL,
        model_version=trace.model_version,
    )


def finite(value: float) -> float | None:
    """JSON has no infinity: a score too large for a float is sent as the largest one.
    NaN (no score at all) is sent as null; it never alerts."""
    if math.isnan(value):
        return None
    return max(min(value, sys.float_info.max), -sys.float_info.max)


def kafka_key(anomaly: Anomaly) -> bytes:
    """The message's key on the topic: its first service."""
    return anomaly.services[0].encode()


def to_json(anomaly: Anomaly) -> bytes:
    return anomaly.model_dump_json().encode()
