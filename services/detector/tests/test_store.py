"""The detector's tables in platform-db (ADR 0036): what is stored, that a verdict made
again is stored once, the outbox of anomalies not sent yet, and the lock that keeps a
second detector waiting (ADR 0037)."""

from __future__ import annotations

import math
import threading
from collections.abc import Iterator

import pytest

from detector.detect import Finding
from detector.drift import Scored
from detector.model_events import ModelEvent
from detector.store import Store
from detector.verdicts import anomaly_of, to_json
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
        "published_at": None,  # not sent yet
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


def test_the_last_scores_are_every_services_in_the_last_minutes(store: Store) -> None:
    """The latest first, as DriftWatch reads them back after a start."""
    store.save(
        [
            window_score(service=service, start=T0 + i * MINUTE, score=float(i), model_version=i)
            for i in (3, 0, 1, 9)  # minutes without a line are not there
            for service in (PAYMENTS, ORDERS)
        ],
        [],
        SEEN,
    )

    assert store.last_scores(3) == [
        Scored(service, T0 + i * MINUTE, float(i), 2.5, i)
        for i in (9, 3, 1)
        for service in (ORDERS, PAYMENTS)
    ]
    assert len(store.last_scores(100)) == 8


def test_nothing_to_save_is_fine(store: Store, database: Database) -> None:
    assert store.save([], [], SEEN) == 0
    assert database.scalar("SELECT count(*) FROM detector.window_scores") == 0


# ---------------------------------------------------------------- the outbox (ADR 0037)


def test_an_anomaly_waits_in_the_outbox_until_it_is_marked_as_sent(store: Store) -> None:
    first, second = anomalies(window_score(), trace_anomaly())
    later = second.model_copy(update={"detected_at": SEEN + MINUTE})
    store.save([], [later, first], SEEN)

    assert store.unpublished() == [first, later]  # oldest first, exactly as made
    store.mark_published([first.anomaly_id], SEEN + 2 * MINUTE)

    assert store.unpublished() == [later]
    store.mark_published([later.anomaly_id], SEEN + 2 * MINUTE)
    assert store.unpublished() == []


def test_an_anomaly_from_the_outbox_is_the_message_it_was(store: Store) -> None:
    found = anomalies(window_score(score=math.inf), trace_anomaly(keys=("k",) * 250))
    store.save([], found, SEEN)

    assert sorted(to_json(a) for a in store.unpublished()) == sorted(to_json(a) for a in found)


def test_the_outbox_is_read_a_chunk_at_a_time(store: Store) -> None:
    scores = [window_score(start=T0 + n * MINUTE, end=T0 + (n + 1) * MINUTE) for n in range(5)]
    found = anomalies(*scores)
    store.save([], found, SEEN)

    # Found at the same time: then in the order of their IDs.
    assert store.unpublished(limit=2) == sorted(found, key=lambda a: a.anomaly_id)[:2]


def test_a_second_detector_waits_for_the_first_to_stop(database: Database) -> None:
    first, second = Store(database.url), Store(database.url)
    waited = threading.Event()
    got_it = threading.Event()

    def start_second() -> None:
        with second.lock(on_wait=waited.set):
            got_it.set()

    try:
        with first.lock():
            thread = threading.Thread(target=start_second)
            thread.start()
            assert waited.wait(5)
            assert not got_it.wait(0.3)  # still waiting
        assert got_it.wait(5)  # the first stopped: the second goes on
        thread.join(5)
    finally:
        first.close()
        second.close()


def test_model_events_are_stored_in_the_order_they_happened(
    store: Store, database: Database
) -> None:
    events = [
        ModelEvent(T0, "shop_traces", "loaded", None, "a" * 64),  # from a folder
        ModelEvent(T0, "shop_windows", "loaded", 1, "b" * 64),
        ModelEvent(T0 + MINUTE, "shop_windows", "refused", 3, "c" * 64, detail="VersionError: x"),
        ModelEvent(T0 + MINUTE, "shop_windows", "swapped", 2, "d" * 64, previous=1),
    ]

    store.save_model_events(events[:2])
    store.save_model_events([])
    store.save_model_events(events[2:])

    rows = database.rows("SELECT * FROM detector.model_events ORDER BY event_id")
    assert [ModelEvent(**{k: v for k, v in row.items() if k != "event_id"}) for row in rows] == (
        events
    )
