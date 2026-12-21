"""The correlator's core (ADR 0041): which anomalies make one incident, how bad it is,
and when it resolves, in the lines' own time."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from datetime import timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from correlator.correlate import RESOLVE_AFTER, Correlator, Event, EventKind, Incident, Severity
from correlator_testing import (
    DB_ERROR,
    DECLINED,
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
from py_common.contracts import Anomaly


def correlator(resolve_after: timedelta = RESOLVE_AFTER) -> Correlator:
    return Correlator(resolve_after=resolve_after, clock=lambda: NOW)


# Functions, not `core.open` itself: mypy would hold on to what an earlier assert said
# about `core.open`, which the next call to the core changes.
def is_open(core: Correlator) -> bool:
    return core.open is not None


def severity(core: Correlator) -> Severity | None:
    return None if core.open is None else core.open.severity


def events(*kinds_and_severities: tuple[EventKind, Severity], incident_id: str) -> list[Event]:
    return [Event(incident_id, kind, severity, NOW) for kind, severity in kinds_and_severities]


def test_the_first_anomaly_opens_an_incident_named_after_it() -> None:
    first = window(ORDERS, minute=1, unseen=[(DB_ERROR, 3)])
    core = correlator()

    core.add(first)

    changes = core.take()
    assert core.open is changes.incidents[first.anomaly_id]
    assert core.open == Incident(
        incident_id=first.anomaly_id,
        severity="minor",
        started=T0 + MINUTE,
        last_end=T0 + 2 * MINUTE,
        detected_at=first.detected_at,
        opened_at=NOW,
        services=[ORDERS],
        windows=1,
        unseen=core.open.unseen,
    )
    assert core.open.top_unseen() == [(DB_ERROR, 3)]
    assert [(link.incident_id, link.anomaly, link.joined_at) for link in changes.links] == [
        (first.anomaly_id, first, NOW)
    ]
    assert changes.events == events(("opened", "minor"), incident_id=first.anomaly_id)


def test_every_anomaly_while_it_is_open_joins_it_whatever_its_service() -> None:
    found = [window(ORDERS, minute=1), trace((SF, ORDERS), 75 * S), window(PAYMENTS, minute=2)]
    core = correlator()

    for anomaly in found:
        core.add(anomaly)

    changes = core.take()
    [incident] = changes.incidents.values()
    assert incident.incident_id == found[0].anomaly_id
    assert incident.services == [ORDERS, SF, PAYMENTS]  # in the order they first alerted
    assert (incident.windows, incident.traces) == (2, 1)
    assert [link.anomaly for link in changes.links] == found
    assert {link.incident_id for link in changes.links} == {incident.incident_id}
    assert [event.kind for event in changes.events] == ["opened"]


def test_its_times_span_its_anomalies_in_whatever_order_they_come() -> None:
    late_trace = trace(at=2 * MINUTE + 50 * S)  # judged before the minute below closed
    early_window = window(minute=1)
    core = correlator()

    core.add(late_trace)
    core.add(early_window)

    assert core.open is not None
    assert core.open.started == T0 + MINUTE
    assert core.open.last_end == late_trace.end
    assert core.open.detected_at == late_trace.detected_at  # the first one's


@pytest.mark.parametrize(
    ("found", "severity"),
    [
        ([window()], "minor"),
        ([trace()], "minor"),
        ([window(errors=3)], "major"),
        ([trace(errors=2)], "major"),
        ([window(lines=0)], "critical"),  # a service went silent
        ([window(ORDERS, errors=3), window(PAYMENTS, errors=1)], "critical"),
        ([window(ORDERS, 1, errors=3), window(ORDERS, 2, errors=1)], "major"),  # one service
        # A request's error lines do not say which service wrote them.
        ([trace((SF, ORDERS), errors=2), window(ORDERS, errors=3)], "major"),
    ],
)
def test_severity(found: Sequence[Anomaly], severity: Severity) -> None:
    core = correlator()

    for anomaly in found:
        core.add(anomaly)

    assert core.open is not None
    assert core.open.severity == severity


def test_severity_only_rises_and_each_rise_is_an_event() -> None:
    first = trace()
    core = correlator()

    core.add(first)  # minor
    core.add(window(ORDERS, errors=3))  # major
    core.add(trace(at=75 * S))  # no errors: still major
    assert severity(core) == "major"
    core.add(window(PAYMENTS, lines=0))  # critical: payments went silent
    core.add(window(SF, minute=3))  # nothing unusual about this one alone

    assert severity(core) == "critical"
    assert core.open is not None
    assert core.open.silent_services == [PAYMENTS]
    assert core.open.error_services == [ORDERS]
    assert core.take().events == events(
        ("opened", "minor"), ("escalated", "major"), ("escalated", "critical"),
        incident_id=first.anomaly_id,
    )  # fmt: skip


def test_an_incident_opened_as_critical_has_no_escalation() -> None:
    first = window(lines=0)
    core = correlator()

    core.add(first)
    core.add(window(errors=4))

    assert core.take().events == events(("opened", "critical"), incident_id=first.anomaly_id)


def test_it_resolves_once_three_minutes_past_its_last_anomaly_are_judged() -> None:
    first = window(minute=1, errors=2)  # ends at T0 + 2 min
    core = correlator()
    core.add(first)
    core.take()

    core.progress(T0 + 5 * MINUTE - timedelta(microseconds=1))
    assert is_open(core)
    assert not core.take()

    core.progress(T0 + 5 * MINUTE)  # minutes 2, 3 and 4 judged, none unusual
    assert not is_open(core)
    changes = core.take()
    [incident] = changes.incidents.values()
    assert (incident.status, incident.resolved_at) == ("resolved", NOW)
    assert changes.events == events(("resolved", "major"), incident_id=first.anomaly_id)
    assert changes.links == []


def test_a_later_anomaly_puts_off_the_resolution() -> None:
    core = correlator()
    core.add(window(minute=1))
    core.progress(T0 + 4 * MINUTE)
    core.add(trace(at=4 * MINUTE + 30 * S))  # ends at 4:30.013

    core.progress(T0 + 7 * MINUTE + 30 * S)
    assert is_open(core)

    core.progress(T0 + 7 * MINUTE + 31 * S)
    assert not is_open(core)


def test_how_long_it_waits_can_be_set() -> None:
    core = correlator(resolve_after=MINUTE)
    core.add(window(minute=1))

    core.progress(T0 + 3 * MINUTE)

    assert not is_open(core)


def test_a_marker_behind_the_latest_changes_nothing() -> None:
    """After the detector restarts, its first marker can be a little behind."""
    core = correlator()
    core.progress(T0 + 10 * MINUTE)
    core.add(window(minute=1))  # an old one: it waits for the next marker

    core.progress(T0 + 3 * MINUTE)

    assert core.judged_until == T0 + 10 * MINUTE
    assert not is_open(core)


def test_after_it_resolves_the_next_anomaly_opens_a_new_incident() -> None:
    first, second = window(minute=1), window(PAYMENTS, minute=6)
    core = correlator()

    core.add(first)
    core.progress(T0 + 5 * MINUTE)
    core.add(second)

    changes = core.take()
    assert [(i.incident_id, i.status) for i in changes.incidents.values()] == [
        (first.anomaly_id, "resolved"),
        (second.anomaly_id, "open"),
    ]
    assert [(e.incident_id, e.kind) for e in changes.events] == [
        (first.anomaly_id, "opened"),
        (first.anomaly_id, "resolved"),
        (second.anomaly_id, "opened"),
    ]
    assert [link.incident_id for link in changes.links] == [first.anomaly_id, second.anomaly_id]
    assert core.open is not None
    assert core.open.services == [PAYMENTS]


def test_markers_alone_change_nothing() -> None:
    core = correlator()

    core.progress(T0 + MINUTE)
    core.progress(T0 + 2 * MINUTE)

    assert core.judged_until == T0 + 2 * MINUTE
    assert not core.take()


def test_unseen_keys_add_up_and_rank_by_lines_then_key() -> None:
    core = correlator()

    core.add(window(minute=1, unseen=[(DB_ERROR, 3), (FAILED, 1)]))
    core.add(trace(unseen=[(FAILED, 4), (DECLINED, 2)]))
    core.add(window(PAYMENTS, minute=1, unseen=[(DECLINED, 1)]))

    assert core.open is not None
    assert core.open.top_unseen() == [(FAILED, 5), (DB_ERROR, 3), (DECLINED, 3)]
    assert core.open.top_unseen(1) == [(FAILED, 5)]


def test_it_keeps_its_first_five_requests_as_samples() -> None:
    found = [trace(at=60 * S + n * S) for n in range(7)]
    core = correlator()

    for anomaly in found:
        core.add(anomaly)

    assert core.open is not None
    assert core.open.sample_traces == [anomaly.trace_id for anomaly in found[:5]]
    assert core.open.traces == 7


def test_take_hands_the_changes_over_once() -> None:
    core = correlator()
    core.add(window())

    assert core.take()
    assert not core.take()


def test_after_a_restart_it_carries_on_with_the_open_incident() -> None:
    first = window(ORDERS, minute=1, errors=1)
    before = correlator()
    before.add(first)
    assert before.open is not None
    left = copy.deepcopy(before.open)  # as store.py loads it

    after = Correlator(left, clock=lambda: NOW)
    after.add(window(PAYMENTS, minute=2, errors=1))
    after.progress(T0 + 6 * MINUTE)

    changes = after.take()
    [incident] = changes.incidents.values()
    assert incident.incident_id == first.anomaly_id
    assert (incident.severity, incident.status) == ("critical", "resolved")
    assert changes.events == events(
        ("escalated", "critical"), ("resolved", "critical"), incident_id=first.anomaly_id
    )


def test_a_resolved_incident_is_not_an_open_one() -> None:
    core = correlator()
    core.add(window())
    core.progress(T0 + 10 * MINUTE)
    [resolved] = core.take().incidents.values()

    with pytest.raises(ValueError, match="resolved already"):
        Correlator(resolved)


@given(
    minutes=st.dictionaries(
        st.integers(0, 40),
        st.lists(st.sampled_from([ORDERS, PAYMENTS, SF]), min_size=1, max_size=3, unique=True),
        min_size=1,
    )
)
def test_minutes_with_fewer_than_three_normal_minutes_between_them_are_one_incident(
    minutes: dict[int, list[str]],
) -> None:
    """The detector's order (ADR 0040): a minute's anomalies, then a marker at its end."""
    core = correlator()
    for minute in range(max(minutes) + 4):
        for service in minutes.get(minute, []):
            core.add(window(service, minute))
        core.progress(T0 + (minute + 1) * MINUTE)
    changes = core.take()

    expected: list[list[int]] = []
    for minute in sorted(minutes):
        if expected and minute - expected[-1][-1] - 1 < 3:
            expected[-1].append(minute)
        else:
            expected.append([minute])
    incidents = list(changes.incidents.values())
    assert [(i.started, i.last_end) for i in incidents] == [
        (T0 + group[0] * MINUTE, T0 + (group[-1] + 1) * MINUTE) for group in expected
    ]
    assert all(incident.status == "resolved" for incident in incidents)
    assert not is_open(core)
    joined = {link.anomaly.start: link.incident_id for link in changes.links}
    for group, incident in zip(expected, incidents, strict=True):
        assert {joined[T0 + m * MINUTE] for m in group} == {incident.incident_id}
