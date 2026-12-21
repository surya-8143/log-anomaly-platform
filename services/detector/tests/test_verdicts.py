"""Findings as anomalies messages (ADR 0036): which findings become one, their IDs, and
the writer's side of the contract (``contracts/anomalies.schema.json``, ADR 0027)."""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from datetime import timedelta
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from contracts_testing import errors, undeclared_fields
from detector.detect import Detector, Finding
from detector.models import Models
from detector.verdicts import anomaly_id, anomaly_of, finite, kafka_key, to_json
from detector_testing import (
    DB_ERROR,
    FAILED,
    MINUTE,
    ORDERS,
    PAYMENTS,
    SEEN,
    SF,
    T0,
    Trained,
    lines_of,
    shop_rows,
    trace_anomaly,
    window_score,
)
from py_common.contracts import Anomaly

TOPIC = "anomalies"


def message(anomaly: Anomaly | None) -> dict[str, Any]:
    """As readers of the topic get it, checked against the schema file."""
    assert anomaly is not None
    sent: dict[str, Any] = json.loads(to_json(anomaly))
    assert errors(TOPIC, sent) == []
    assert undeclared_fields(TOPIC, sent) == set()
    return sent


# ---------------------------------------------------------------- windows


def test_an_alerting_window_becomes_an_anomaly() -> None:
    sent = message(anomaly_of(window_score(), SEEN))

    assert {k: v for k, v in sent.items() if k != "anomaly_id"} == {
        "kind": "window",
        "detected_at": "2026-12-21T10:02:16.000250Z",
        "start": "2026-12-21T10:01:00Z",
        "end": "2026-12-21T10:02:00Z",
        "services": [ORDERS],
        "trace_id": None,
        "score": 12.5,
        "threshold": 2.5,
        "lines": 40,
        "errors": 6,
        "keys": None,
        "unseen": [{"key": DB_ERROR, "lines": 3}, {"key": FAILED, "lines": 3}],
        "model": "shop_windows",
        "model_version": 2,
    }


def test_a_window_below_its_threshold_is_no_anomaly() -> None:
    assert anomaly_of(window_score(score=2.4999), SEEN) is None
    assert anomaly_of(window_score(score=2.5), SEEN) is not None  # score >= threshold


def test_a_silent_service_and_a_model_from_a_folder_are_sent_as_they_are() -> None:
    sent = message(anomaly_of(window_score(service=PAYMENTS, lines=0, errors=0, unseen=(),
                                     model_version=None), SEEN))  # fmt: skip

    assert (sent["services"], sent["lines"], sent["unseen"]) == ([PAYMENTS], 0, [])
    assert sent["model_version"] is None


def test_a_score_too_large_for_json_is_sent_as_the_largest_float() -> None:
    sent = message(anomaly_of(window_score(score=math.inf), SEEN))

    assert sent["score"] == sys.float_info.max
    assert finite(-math.inf) == -sys.float_info.max
    assert finite(math.nan) is None
    assert anomaly_of(window_score(score=math.nan), SEEN) is None  # NaN >= threshold is false


# ---------------------------------------------------------------- traces


def test_an_anomalous_trace_becomes_an_anomaly() -> None:
    sent = message(anomaly_of(trace_anomaly(), SEEN))

    assert sent["kind"] == "trace"
    assert sent["trace_id"] == "ab" * 16
    assert sent["services"] == [SF, ORDERS]
    assert sent["keys"] == list(trace_anomaly().keys)
    assert (sent["lines"], sent["errors"]) == (4, 3)
    assert (sent["score"], sent["threshold"]) == (None, None)
    assert sent["unseen"] == [{"key": DB_ERROR, "lines": 2}, {"key": FAILED, "lines": 1}]
    assert (sent["model"], sent["model_version"]) == ("shop_traces", 1)


def test_a_long_trace_sends_its_first_100_keys_and_counts_them_all() -> None:
    keys = tuple(f"{ORDERS} | info | retry {n % 7}" for n in range(250))

    sent = message(anomaly_of(trace_anomaly(keys=keys, new_keys=tuple(sorted(set(keys)))), SEEN))

    assert sent["lines"] == 250
    assert sent["keys"] == list(keys[:100])
    assert [u["lines"] for u in sent["unseen"]] == [36, 36, 36]  # 250 = 7 x 35 + 5
    assert len(sent["unseen"]) == 3


def test_the_message_is_keyed_by_its_first_service() -> None:
    assert kafka_key(anomaly_of(trace_anomaly(), SEEN)) == SF.encode()  # type: ignore[arg-type]
    assert kafka_key(anomaly_of(window_score(), SEEN)) == ORDERS.encode()  # type: ignore[arg-type]


# ---------------------------------------------------------------- IDs


def test_the_same_verdict_always_has_the_same_id() -> None:
    first = anomaly_of(window_score(), SEEN)
    again = anomaly_of(window_score(score=99.0), SEEN + timedelta(minutes=5))  # later, re-scored

    assert first is not None
    assert again is not None
    assert first.anomaly_id == again.anomaly_id
    assert len(first.anomaly_id) == 32


def test_another_service_minute_trace_or_model_version_is_another_anomaly() -> None:
    def id_of(finding: Finding) -> str:
        anomaly = anomaly_of(finding, SEEN)
        assert anomaly is not None
        return anomaly.anomaly_id

    findings: list[Finding] = [
        window_score(),
        window_score(service=SF),
        window_score(start=T0 + 2 * MINUTE, end=T0 + 3 * MINUTE),
        window_score(model_version=3),
        window_score(model_version=None),
        trace_anomaly(),
        trace_anomaly(trace_id="cd" * 16),
        trace_anomaly(model_version=2),
    ]
    ids = {id_of(f) for f in findings}

    assert len(ids) == 8
    assert anomaly_id("window", ORDERS, T0, "shop_windows", 2) != anomaly_id(
        "trace", ORDERS, T0, "shop_windows", 2
    )


# ---------------------------------------------------------------- the writer's side of the contract


def test_every_anomaly_of_made_up_faults_keeps_the_contract(trained: Trained) -> None:
    rows = shop_rows(T0, 20, seed=11, broken=[3, 4], silent_payments=[8], slow=[12],
                     new_route=[15])  # fmt: skip
    detector = Detector(Models.load(trained.traces, trained.windows, window_version=4))
    found = [f for line in lines_of(rows) for f in detector.add(line)]
    found += detector.add(lines_of(shop_rows(T0 + 60 * MINUTE, 1, seed=12))[0])

    sent = [message(a) for f in found if (a := anomaly_of(f, SEEN)) is not None]

    kinds = Counter(m["kind"] for m in sent)
    assert kinds["window"] == detector.stats.windows_alerting > 0
    assert kinds["trace"] == detector.stats.traces_alerting > 0
    assert all(len(set(m["services"])) == len(m["services"]) for m in sent)
    assert len({m["anomaly_id"] for m in sent}) == len(sent)


# Any character UTF-8 can hold, NUL included, so no half of a UTF-16 pair: log-ingestor
# removes those (events.py), and a logs.parsed message holding one is invalid JSON.
KEY = st.text(st.characters(codec="utf-8"), min_size=1, max_size=40)


@given(
    keys=st.lists(KEY, min_size=1, max_size=150),
    services=st.lists(st.text(min_size=1, max_size=64), min_size=1, max_size=4, unique=True),
    errors_=st.integers(0, 150),
)
def test_whatever_a_trace_holds_its_message_keeps_the_contract(
    keys: list[str], services: list[str], errors_: int
) -> None:
    new = tuple(dict.fromkeys(sorted(keys[::2])))
    anomaly = trace_anomaly(
        keys=tuple(keys), new_keys=new, services=tuple(services), errors=errors_
    )

    sent = message(anomaly_of(anomaly, SEEN))

    assert sent["lines"] == len(keys)
    assert Anomaly.model_validate_json(to_json(anomaly_of(anomaly, SEEN)), strict=True)  # type: ignore[arg-type]


@given(
    score=st.floats(allow_nan=False),
    threshold=st.floats(allow_nan=False, allow_infinity=False),
)
def test_whatever_a_window_scores_its_message_keeps_the_contract(
    score: float, threshold: float
) -> None:
    anomaly = anomaly_of(window_score(score=score, threshold=threshold), SEEN)

    if score >= threshold:
        assert message(anomaly)["threshold"] == threshold
    else:
        assert anomaly is None
