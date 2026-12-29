"""The detector's tables in platform-db (ADR 0036): what is stored, that a verdict made
again is stored once, the outbox of anomalies not sent yet, and the lock that keeps a
second detector waiting (ADR 0037)."""

from __future__ import annotations

import math
import threading
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from detector.detect import Finding
from detector.drift import Scored, Written
from detector.model_events import KINDS, ModelEvent
from detector.shadow import ShadowMinute
from detector.store import Store
from detector.training import TrainingMinute, TrainingTraces, TrainingWindow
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


# ---------------------------------------------------------------- for the training (ADR 0104)

CREATED = f"{ORDERS} | info | order created"


def training_minute(n: int = 1, created: int = 3) -> TrainingMinute:
    """One minute of two services, one of them silent, and of two patterns."""
    start = T0 + n * MINUTE
    span: dict[str, Any] = {"start": start, "end": start + MINUTE}
    counts: dict[str, Any] = {"errors": 0, "warnings": 0, "requests": 0, "server_errors": 0}
    times: dict[str, Any] = {
        "duration_p50_ms": 1.5,
        "duration_p95_ms": 2.5,
        "duration_max_ms": 7.25,
    }
    no_times: dict[str, Any] = dict.fromkeys(times)
    return TrainingMinute(
        start,
        (
            TrainingWindow(service=ORDERS, keys={CREATED: created, DB_ERROR: 1}, lines=created + 1,
                           **span, **{**counts, "errors": 1}, **times),
            TrainingWindow(service=PAYMENTS, keys={}, lines=0, **span, **counts,
                           **no_times),
        ),
        (
            TrainingTraces(start, (CREATED,), traces=created, errors=0),
            TrainingTraces(start, (DB_ERROR, CREATED), traces=1, errors=1),
        ),
    )  # fmt: skip


def test_a_minute_is_stored_for_the_training(store: Store, database: Database) -> None:
    store.save([], [], SEEN, [training_minute()])

    span = {"start_at": T0 + MINUTE, "end_at": T0 + 2 * MINUTE}
    assert database.rows("SELECT * FROM detector.training_windows ORDER BY service") == [
        {**span, "service": ORDERS, "keys": {CREATED: 3, DB_ERROR: 1}, "lines": 4, "errors": 1,
         "warnings": 0, "requests": 0, "server_errors": 0,
         "duration_p50_ms": 1.5, "duration_p95_ms": 2.5, "duration_max_ms": 7.25},
        {**span, "service": PAYMENTS, "keys": {}, "lines": 0, "errors": 0,
         "warnings": 0, "requests": 0, "server_errors": 0,
         "duration_p50_ms": None, "duration_p95_ms": None, "duration_max_ms": None},
    ]  # fmt: skip
    assert database.rows(
        "SELECT start_at, keys, traces, errors FROM detector.training_traces ORDER BY traces DESC"
    ) == [
        {"start_at": T0 + MINUTE, "keys": [CREATED], "traces": 3, "errors": 0},
        {"start_at": T0 + MINUTE, "keys": [DB_ERROR, CREATED], "traces": 1, "errors": 1},
    ]


def test_a_minute_kept_again_is_stored_once(store: Store, database: Database) -> None:
    store.save([], [], SEEN, [training_minute()])

    store.save([], [], SEEN, [training_minute(created=9)])

    assert database.scalar("SELECT sum(lines) FROM detector.training_windows") == 4
    assert database.scalar("SELECT sum(traces) FROM detector.training_traces") == 4


def test_a_pattern_may_be_longer_than_an_index_takes(store: Store, database: Database) -> None:
    long = TrainingTraces(T0, tuple(f"{CREATED} {n:04}" for n in range(500)), traces=1, errors=0)

    store.save([], [], SEEN, [TrainingMinute(T0, (), (long,))])

    assert database.scalar("SELECT jsonb_array_length(keys) FROM detector.training_traces") == 500


def test_the_last_lines_are_every_services_in_the_last_minutes(store: Store) -> None:
    """The latest first, as DriftWatch reads them back after a start."""
    store.save([], [], SEEN, [training_minute(n, created=n) for n in (3, 1, 2, 9)])

    assert store.last_lines(3) == [
        one
        for n in (9, 3, 2)
        for one in (
            Written(ORDERS, T0 + n * MINUTE, {CREATED: n, DB_ERROR: 1}),
            Written(PAYMENTS, T0 + n * MINUTE, {}),
        )
    ]
    assert len(store.last_lines(100)) == 8


def test_only_minutes_before_the_limit_are_deleted(store: Store, database: Database) -> None:
    store.save([window_score()], [], SEEN, [training_minute(n) for n in range(5)])

    assert store.drop_training(T0 + 3 * MINUTE) == 3

    assert database.rows(
        "SELECT 'windows' AS what, start_at, count(*) FROM detector.training_windows GROUP BY 2"
        " UNION ALL SELECT 'traces', start_at, count(*) FROM detector.training_traces GROUP BY 2"
        " ORDER BY 1, 2"
    ) == [
        {"what": what, "start_at": T0 + n * MINUTE, "count": 2}
        for what in ("traces", "windows")
        for n in (3, 4)
    ]
    assert database.scalar("SELECT count(*) FROM detector.window_scores") == 1  # kept for good
    assert store.drop_training(T0 + 3 * MINUTE) == 0


def shadow_minute(n: int, **changes: Any) -> ShadowMinute:
    start = T0 + n * MINUTE
    one = ShadowMinute(start, "shop_windows", 5, 4, start + MINUTE, 3, 1, 0, 0.25)
    return replace(one, **changes)


def test_what_a_challenger_said_is_stored_once(store: Store, database: Database) -> None:
    store.save_shadow([shadow_minute(1), shadow_minute(1, model="shop_traces", judged=40)])

    store.save_shadow([shadow_minute(1, alerts=9), shadow_minute(1, version=6), shadow_minute(2)])
    store.save_shadow([])

    rows = database.rows("SELECT * FROM detector.shadow_minutes ORDER BY model, version, start_at")
    assert [ShadowMinute(**row) for row in rows] == [
        shadow_minute(1, model="shop_traces", judged=40),
        shadow_minute(1),
        shadow_minute(2),
        shadow_minute(1, version=6),
    ]


def test_what_a_challenger_said_goes_with_the_minute(store: Store, database: Database) -> None:
    store.save_shadow([shadow_minute(n) for n in range(5)])

    store.drop_training(T0 + 3 * MINUTE)

    starts = "SELECT array_agg(start_at ORDER BY start_at) FROM detector.shadow_minutes"
    assert database.scalar(starts) == [T0 + 3 * MINUTE, T0 + 4 * MINUTE]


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


def test_every_kind_of_model_event_is_stored(store: Store, database: Database) -> None:
    store.save_model_events([ModelEvent(T0, "shop_windows", kind, 1) for kind in KINDS])

    kinds = "SELECT array_agg(kind ORDER BY event_id) FROM detector.model_events"
    assert database.scalar(kinds) == list(KINDS)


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
