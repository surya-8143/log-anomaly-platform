"""The detector's tables in platform-db (ADR 0036): what is stored, and that a verdict
made again is stored once."""

from __future__ import annotations

import math
from collections.abc import Iterator

import pytest

from detector.detect import Finding
from detector.store import Store
from detector.verdicts import anomaly_of
from detector_testing import (
    DB_ERROR,
    FAILED,
    MINUTE,
    ORDERS,
    PAYMENTS,
    SEEN,
    SF,
    T0,
    trace_anomaly,
    window_score,
)
from ingestor_testing import Database
from py_common.contracts import Anomaly


@pytest.fixture
def store(database: Database) -> Iterator[Store]:
    store = Store(database.url)
    yield store
    store.close()


def anomalies(*findings: Finding) -> list[Anomaly]:
    return [a for f in findings if (a := anomaly_of(f, SEEN)) is not None]


def test_every_scored_window_is_stored_alerting_or_not(store: Store, database: Database) -> None:
    scores = [
        window_score(),
        window_score(service=PAYMENTS, score=0.5, lines=0, errors=0, unseen=()),
    ]

    store.save(scores, [], SEEN)

    assert database.rows(
        "SELECT service, start_at, end_at, score, threshold, alert, lines, errors,"
        " model_version, scored_at FROM detector.window_scores ORDER BY service"
    ) == [
        {"service": ORDERS, "start_at": T0 + MINUTE, "end_at": T0 + 2 * MINUTE, "score": 12.5,
         "threshold": 2.5, "alert": True, "lines": 40, "errors": 6, "model_version": 2,
         "scored_at": SEEN},
        {"service": PAYMENTS, "start_at": T0 + MINUTE, "end_at": T0 + 2 * MINUTE, "score": 0.5,
         "threshold": 2.5, "alert": False, "lines": 0, "errors": 0, "model_version": 2,
         "scored_at": SEEN},
    ]  # fmt: skip


def test_an_anomaly_is_stored_as_it_is_sent(store: Store, database: Database) -> None:
    found = anomalies(window_score(), trace_anomaly())

    assert store.save([window_score()], found, SEEN) == 2

    rows = {row["kind"]: row for row in database.rows("SELECT * FROM detector.anomalies")}
    assert rows["window"] == {
        "anomaly_id": found[0].anomaly_id,
        "kind": "window",
        "detected_at": SEEN,
        "start_at": T0 + MINUTE,
        "end_at": T0 + 2 * MINUTE,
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
    assert rows["trace"]["services"] == [SF, ORDERS]
    assert rows["trace"]["keys"] == list(trace_anomaly().keys)
    assert rows["trace"]["trace_id"] == "ab" * 16
    assert (rows["trace"]["score"], rows["trace"]["model"]) == (None, "shop_traces")


def test_a_verdict_made_again_is_stored_once(store: Store, database: Database) -> None:
    store.save([window_score()], anomalies(window_score(), trace_anomaly()), SEEN)

    # After a restart: the same window and trace, judged again a little later.
    again = store.save(
        [window_score(score=13.0)],
        anomalies(window_score(score=13.0), trace_anomaly()),
        SEEN + MINUTE,
    )

    assert again == 0
    assert database.scalar("SELECT count(*) FROM detector.anomalies") == 2
    assert database.scalar("SELECT score FROM detector.window_scores") == 12.5  # the first


def test_a_score_beyond_any_float_is_stored_as_infinity(store: Store, database: Database) -> None:
    store.save([window_score(score=math.inf)], anomalies(window_score(score=math.inf)), SEEN)

    assert database.scalar("SELECT score FROM detector.window_scores") == math.inf
    assert database.scalar("SELECT score FROM detector.anomalies") > 1e308  # as sent


def test_many_rows_go_in_one_save(store: Store, database: Database) -> None:
    scores = [window_score(start=T0 + n * MINUTE, end=T0 + (n + 1) * MINUTE) for n in range(7_000)]

    assert store.save(scores, anomalies(*scores), SEEN) == 7_000  # 105,000 values

    assert database.scalar("SELECT count(*) FROM detector.window_scores") == 7_000


def test_nothing_to_save_is_fine(store: Store, database: Database) -> None:
    assert store.save([], [], SEEN) == 0
    assert database.scalar("SELECT count(*) FROM detector.window_scores") == 0
