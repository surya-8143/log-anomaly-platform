"""The correlator's tables in platform-db (ADR 0041): an incident as it is now, its
anomalies and events, the open incident loaded back after a restart, repeats found by
anomaly ID, one open incident at most, and the lock that keeps a second correlator
waiting."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from sqlalchemy.exc import IntegrityError

from correlator.correlate import Correlator, Event
from correlator.store import Store
from correlator_testing import (
    DB_ERROR,
    FAILED,
    MINUTE,
    NOW,
    ORDERS,
    PAYMENTS,
    SF,
    T0,
    S,
    trace,
    window,
)
from ingestor_testing import Database


@pytest.fixture
def store(database: Database) -> Iterator[Store]:
    store = Store(database.url)
    yield store
    store.close()


def correlator() -> Correlator:
    return Correlator(clock=lambda: NOW)


def test_an_incident_is_stored_with_its_anomalies_and_events(
    store: Store, database: Database
) -> None:
    first = window(ORDERS, minute=1, errors=3, unseen=[(DB_ERROR, 3), (FAILED, 1)])
    second = trace((SF, ORDERS), 75 * S, errors=1, unseen=[(FAILED, 2)])
    core = correlator()
    core.add(first)
    core.add(second)

    store.save(core.take())

    assert database.rows("SELECT * FROM incidents.incidents") == [
        {
            "incident_id": first.anomaly_id,
            "status": "open",
            "severity": "major",
            "started_at": T0 + MINUTE,
            "last_end_at": T0 + 2 * MINUTE,
            "detected_at": first.detected_at,
            "opened_at": NOW,
            "resolved_at": None,
            "services": [ORDERS, SF],
            "silent_services": [],
            "error_services": [ORDERS],
            "windows": 1,
            "traces": 1,
            "unseen": [{"key": DB_ERROR, "lines": 3}, {"key": FAILED, "lines": 3}],  # a tie
            "sample_traces": [second.trace_id],
        }
    ]
    assert database.rows(
        "SELECT anomaly_id, incident_id, kind, start_at, end_at, services, trace_id, score,"
        " threshold, lines, errors, detected_at, joined_at"
        " FROM incidents.incident_anomalies ORDER BY start_at"
    ) == [
        {"anomaly_id": first.anomaly_id, "incident_id": first.anomaly_id, "kind": "window",
         "start_at": first.start, "end_at": first.end, "services": [ORDERS], "trace_id": None,
         "score": 12.5, "threshold": 2.5, "lines": 40, "errors": 3,
         "detected_at": first.detected_at, "joined_at": NOW},
        {"anomaly_id": second.anomaly_id, "incident_id": first.anomaly_id, "kind": "trace",
         "start_at": second.start, "end_at": second.end, "services": [SF, ORDERS],
         "trace_id": second.trace_id, "score": None, "threshold": None, "lines": 6,
         "errors": 1, "detected_at": second.detected_at, "joined_at": NOW},
    ]  # fmt: skip
    assert database.rows(
        "SELECT event_id, incident_id, kind, severity, at FROM incidents.incident_events"
    ) == [
        {"event_id": 1, "incident_id": first.anomaly_id, "kind": "opened", "severity": "major",
         "at": NOW},
    ]  # fmt: skip


def test_an_incident_is_written_again_as_it_changes(store: Store, database: Database) -> None:
    first = window(ORDERS, minute=1)
    core = correlator()
    core.add(first)
    store.save(core.take())

    core.add(window(PAYMENTS, minute=2, lines=0))
    core.progress(T0 + 6 * MINUTE)
    store.save(core.take())

    [row] = database.rows("SELECT * FROM incidents.incidents")
    assert (row["status"], row["severity"], row["resolved_at"]) == ("resolved", "critical", NOW)
    assert (row["services"], row["silent_services"]) == ([ORDERS, PAYMENTS], [PAYMENTS])
    assert (row["last_end_at"], row["windows"]) == (T0 + 3 * MINUTE, 2)
    assert database.rows(
        "SELECT kind, severity FROM incidents.incident_events ORDER BY event_id"
    ) == [
        {"kind": "opened", "severity": "minor"},
        {"kind": "escalated", "severity": "critical"},
        {"kind": "resolved", "severity": "critical"},
    ]
    assert database.scalar("SELECT count(*) FROM incidents.incident_anomalies") == 2


def test_the_open_incident_is_loaded_back_as_it_was(store: Store) -> None:
    core = correlator()
    core.add(window(ORDERS, minute=1, errors=2, unseen=[(DB_ERROR, 3), (FAILED, 1)]))
    core.add(trace((SF, ORDERS), 80 * S, unseen=[(FAILED, 4)]))
    core.add(window(PAYMENTS, minute=2, lines=0))
    store.save(core.take())

    assert store.open_incident() == core.open


def test_no_incident_is_open_once_it_resolved(store: Store) -> None:
    assert store.open_incident() is None

    core = correlator()
    core.add(window())
    core.progress(T0 + 10 * MINUTE)
    store.save(core.take())

    assert store.open_incident() is None


def test_one_batch_can_resolve_an_incident_and_open_the_next(
    store: Store, database: Database
) -> None:
    first, second = window(ORDERS, minute=1), window(PAYMENTS, minute=9)
    core = correlator()
    core.add(first)
    store.save(core.take())

    core.progress(T0 + 5 * MINUTE)
    core.add(second)
    store.save(core.take())

    assert database.rows(
        "SELECT incident_id, status FROM incidents.incidents ORDER BY started_at"
    ) == [
        {"incident_id": first.anomaly_id, "status": "resolved"},
        {"incident_id": second.anomaly_id, "status": "open"},
    ]


def test_two_incidents_cannot_both_be_open(store: Store) -> None:
    one, other = correlator(), correlator()
    one.add(window(ORDERS, minute=1))
    other.add(window(PAYMENTS, minute=1))
    store.save(one.take())

    with pytest.raises(IntegrityError, match="ix_incidents_one_open"):
        store.save(other.take())


def test_a_batch_is_stored_whole_or_not_at_all(store: Store, database: Database) -> None:
    first = window(ORDERS, minute=1)
    core = correlator()
    core.add(first)
    store.save(core.take())

    core.add(window(PAYMENTS, minute=2, errors=1))
    changes = core.take()
    core.add(first)  # a repeat that slipped through: its link is there already
    changes.links += core.take().links

    with pytest.raises(IntegrityError):
        store.save(changes)
    [row] = database.rows("SELECT services, severity FROM incidents.incidents")
    assert row == {"services": [ORDERS], "severity": "minor"}
    assert database.scalar("SELECT count(*) FROM incidents.incident_events") == 1


def test_events_wait_in_the_outbox_with_their_incident_until_marked(
    store: Store, database: Database
) -> None:
    first = window(ORDERS, minute=1)
    core = correlator()
    core.add(first)
    core.add(window(PAYMENTS, minute=2, lines=0))
    store.save(core.take())

    notices = store.unsent(10)

    assert [notice.event for notice in notices] == [
        Event(first.anomaly_id, "opened", "minor", NOW),
        Event(first.anomaly_id, "escalated", "critical", NOW),
    ]
    assert all(notice.incident == core.open for notice in notices)  # as it is now
    assert store.unsent(1) == notices[:1]

    store.mark_notified([notices[0].event_id], "sent", NOW + MINUTE)

    assert store.unsent(10) == notices[1:]
    assert database.rows(
        "SELECT kind, notified_at, notification FROM incidents.incident_events ORDER BY event_id"
    ) == [
        {"kind": "opened", "notified_at": NOW + MINUTE, "notification": "sent"},
        {"kind": "escalated", "notified_at": None, "notification": None},
    ]


def test_an_event_is_marked_once(store: Store, database: Database) -> None:
    core = correlator()
    core.add(window())
    store.save(core.take())
    [notice] = store.unsent(10)

    store.mark_notified([notice.event_id], "expired", NOW)
    store.mark_notified([notice.event_id], "sent", NOW + MINUTE)  # a late repeat

    assert database.rows("SELECT notified_at, notification FROM incidents.incident_events") == [
        {"notified_at": NOW, "notification": "expired"}
    ]


def test_the_live_outbox_is_apart_from_discords(store: Store, database: Database) -> None:
    first = window(ORDERS, minute=1)
    core = correlator()
    core.add(first)
    core.add(window(PAYMENTS, minute=2, lines=0))
    store.save(core.take())
    opened, escalated = store.unsent(10)

    store.mark_notified([opened.event_id], "sent", NOW)

    assert store.unpublished(10) == [opened, escalated]  # Discord's sending is not live's
    store.mark_published([opened.event_id], NOW + MINUTE)
    store.mark_published([opened.event_id], NOW + 2 * MINUTE)  # a late repeat: kept as is
    assert store.unpublished(10) == [escalated]
    assert store.unsent(10) == [escalated]
    assert database.rows(
        "SELECT kind, published_at FROM incidents.incident_events ORDER BY event_id"
    ) == [
        {"kind": "opened", "published_at": NOW + MINUTE},
        {"kind": "escalated", "published_at": None},
    ]


def test_known_says_which_anomalies_were_taken_before(store: Store) -> None:
    taken, new = window(ORDERS, minute=1), window(PAYMENTS, minute=1)
    core = correlator()
    core.add(taken)
    store.save(core.take())

    assert store.known({taken.anomaly_id, new.anomaly_id}) == {taken.anomaly_id}
    assert store.known(set()) == set()


def test_a_second_correlator_waits_for_the_first_to_stop(database: Database) -> None:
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
