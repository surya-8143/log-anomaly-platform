"""The whole correlator (runner.serve) against a real Redpanda and Postgres: anomalies and
progress markers on the topic become incidents in platform-db, the same ones the core
makes of them; a restart carries on with the open incident and drops repeats; it refuses
a topic whose markers could pass the anomalies they cover; incident events reach a
(fake) Discord webhook over HTTP, from the outbox, even across a restart; and they reach
events.live, in order and keeping its contract."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest

from correlator.config import SERVICE, Settings
from correlator.correlate import Correlator
from correlator.runner import TopicError, serve
from correlator_testing import (
    MINUTE,
    NOW,
    ORDERS,
    PAYMENTS,
    SF,
    T0,
    TOKEN,
    FakeDiscord,
    RunningCorrelator,
    S,
    send,
    trace,
    window,
)
from ingestor_testing import Database, Kafka, wait_until
from py_common.contracts import Anomaly, IncidentEvent
from py_common.logs import configure_logging
from unready_testing import Unready

GROUP = "correlator"


@dataclass(frozen=True)
class Surroundings:
    """The correlator's surroundings in one test: its topic, Redpanda, Postgres."""

    kafka: Kafka
    database: Database
    topic: str
    live_topic: str

    def settings(self, **changes: Any) -> Settings:
        values: dict[str, Any] = {
            "kafka_brokers": self.kafka.brokers,
            "anomalies_topic": self.topic,
            "live_topic": self.live_topic,
            "group_id": GROUP,
            "start_from": "earliest",
            "database_url": self.database.url,
            "host": "127.0.0.1",
            "metrics_port": 0,  # any free port: the stack's correlator may be using 8140
            "batch_wait_ms": 100,
        }
        return Settings(**{**values, **changes})

    def send(self, *items: Anomaly | datetime) -> None:
        send(self.kafka.brokers, self.topic, *items)

    def run_until_read(self, **changes: Any) -> None:
        """Runs the correlator until it has marked everything on the topic as read."""
        self.run_until(lambda: not self.kafka.unread(GROUP, self.topic), **changes)

    def run_until(self, condition: Callable[[], bool], **changes: Any) -> None:
        with RunningCorrelator(self.settings(**changes)) as correlator:
            wait_until(lambda: not correlator.running or condition())
        assert correlator.error is None, correlator.error

    def live(self) -> list[IncidentEvent]:
        """What events.live holds, each read as the API reads it."""
        return [
            IncidentEvent.model_validate_json(json.dumps(sent.value), strict=True)
            for sent in self.kafka.read_all(self.live_topic)
        ]

    def published(self) -> bool:
        return not self.database.scalar(
            "SELECT count(*) FROM incidents.incident_events WHERE published_at IS NULL"
        )

    def notifications(self) -> list[str | None]:
        rows = self.database.rows(
            "SELECT notification FROM incidents.incident_events ORDER BY event_id"
        )
        return [row["notification"] for row in rows]

    def incidents(self) -> list[dict[str, Any]]:
        return self.database.rows(
            "SELECT incident_id, status, severity, started_at, last_end_at, services,"
            " windows, traces FROM incidents.incidents ORDER BY started_at"
        )

    def events(self) -> list[tuple[str, str, str]]:
        rows = self.database.rows(
            "SELECT incident_id, kind, severity FROM incidents.incident_events ORDER BY event_id"
        )
        return [(row["incident_id"], row["kind"], row["severity"]) for row in rows]


@pytest.fixture
def surroundings(kafka: Kafka, database: Database) -> Surroundings:
    name = uuid.uuid4().hex[:8]
    surroundings = Surroundings(kafka, database, f"anomalies.{name}", f"events.live.{name}")
    kafka.create_topics(surroundings.topic, surroundings.live_topic, partitions=1)
    return surroundings


def core(*items: Anomaly | datetime) -> Correlator:
    correlator = Correlator(clock=lambda: NOW)
    for item in items:
        if isinstance(item, Anomaly):
            correlator.add(item)
        else:
            correlator.progress(item)
    return correlator


def test_it_makes_the_incidents_the_core_makes_of_the_same_topic(
    surroundings: Surroundings,
) -> None:
    first, second = window(ORDERS, minute=1, errors=3), window(SF, minute=8)
    timeline: list[Anomaly | datetime] = [
        first,
        trace((SF, ORDERS), 70 * S, errors=1),
        T0 + 2 * MINUTE,
        window(PAYMENTS, minute=2, errors=1),  # errors in a second service: critical
        T0 + 3 * MINUTE,
        T0 + 4 * MINUTE,
        T0 + 5 * MINUTE,
        T0 + 6 * MINUTE,  # minutes 3, 4 and 5 normal: resolved
        second,
        T0 + 9 * MINUTE,
    ]
    surroundings.send(*timeline)

    surroundings.run_until_read()

    expected = core(*timeline).take()
    assert surroundings.incidents() == [
        {
            "incident_id": incident.incident_id,
            "status": incident.status,
            "severity": incident.severity,
            "started_at": incident.started,
            "last_end_at": incident.last_end,
            "services": incident.services,
            "windows": incident.windows,
            "traces": incident.traces,
        }
        for incident in expected.incidents.values()
    ]
    assert surroundings.events() == [
        (first.anomaly_id, "opened", "major"),
        (first.anomaly_id, "escalated", "critical"),
        (first.anomaly_id, "resolved", "critical"),
        (second.anomaly_id, "opened", "minor"),
    ]
    assert surroundings.database.scalar("SELECT count(*) FROM incidents.incident_anomalies") == 4


def test_a_restart_carries_on_with_the_open_incident_and_drops_repeats(
    surroundings: Surroundings,
) -> None:
    first = window(ORDERS, minute=1)
    surroundings.send(first, T0 + 2 * MINUTE)
    surroundings.run_until_read()
    assert [row["status"] for row in surroundings.incidents()] == ["open"]

    # The detector sends `first` again (at least once), then more.
    surroundings.send(first, window(ORDERS, minute=2, lines=0), T0 + 6 * MINUTE)
    surroundings.run_until_read()

    [incident] = surroundings.incidents()
    assert (incident["incident_id"], incident["status"]) == (first.anomaly_id, "resolved")
    assert incident["windows"] == 2
    assert [kind for _, kind, _ in surroundings.events()] == ["opened", "escalated", "resolved"]


def test_it_reads_although_redpanda_was_not_ready_at_first(surroundings: Surroundings) -> None:
    """As on a new installation, where it once went on without ever reading, and healthy."""
    surroundings.send(window(ORDERS, minute=1), T0 + 6 * MINUTE)
    with Unready(surroundings.kafka.brokers, times=2) as redpanda:
        surroundings.run_until_read(kafka_brokers=redpanda.brokers)
    assert redpanda.asked > 2
    assert [row["status"] for row in surroundings.incidents()] == ["resolved"]


def test_it_stops_at_once_if_its_topic_is_missing(surroundings: Surroundings) -> None:
    settings = surroundings.settings(anomalies_topic="no.such.topic")

    with pytest.raises(TopicError, match=r"topic no\.such\.topic: .*Unknown topic"):
        serve(settings, threading.Event())


def test_it_refuses_a_topic_with_more_than_one_partition(surroundings: Surroundings) -> None:
    """With several partitions, a marker could pass the anomalies it covers (ADR 0040)."""
    topic = f"{surroundings.topic}.three"
    surroundings.kafka.create_topics(topic, partitions=3)

    with pytest.raises(TopicError, match="3 partitions, not 1"):
        serve(surroundings.settings(anomalies_topic=topic), threading.Event())


def test_it_stops_at_once_if_the_live_topic_is_missing(surroundings: Surroundings) -> None:
    # In a thread: a correlator that did not check would run on, not stop this test.
    with RunningCorrelator(surroundings.settings(live_topic="no.such.topic")) as correlator:
        wait_until(lambda: not correlator.running, timeout_s=30)

    assert isinstance(correlator.error, TopicError)
    assert "topic no.such.topic: " in str(correlator.error)
    assert "Unknown topic" in str(correlator.error)


def test_incident_events_reach_events_live_in_order(surroundings: Surroundings) -> None:
    first = window(ORDERS, minute=1, errors=2)
    surroundings.send(first, window(PAYMENTS, minute=2, lines=0), T0 + 6 * MINUTE)

    surroundings.run_until(lambda: surroundings.events() != [] and surroundings.published())

    sent = surroundings.kafka.read_all(surroundings.live_topic)
    assert {(one.partition, one.key) for one in sent} == {(0, first.anomaly_id.encode())}
    live = surroundings.live()
    assert [(event.kind, event.severity) for event in live] == [
        ("opened", "major"),
        ("escalated", "critical"),
        ("resolved", "critical"),
    ]
    ids = surroundings.database.rows(
        "SELECT event_id FROM incidents.incident_events ORDER BY event_id"
    )
    assert [event.event_id for event in live] == [row["event_id"] for row in ids]
    assert {event.incident.incident_id for event in live} == {first.anomaly_id}
    assert all(sent.value["incident"]["severity"] == "critical" for sent in sent)


def test_events_made_while_it_runs_reach_events_live(surroundings: Surroundings) -> None:
    """Not only those it finds at start: a batch's new events wake the publisher."""
    surroundings.send(T0)  # a marker alone: read, and the outbox found empty
    with RunningCorrelator(surroundings.settings()) as correlator:
        wait_until(lambda: not surroundings.kafka.unread(GROUP, surroundings.topic))
        surroundings.send(window(ORDERS, minute=1))
        wait_until(lambda: not correlator.running or bool(surroundings.events()))
        wait_until(lambda: not correlator.running or surroundings.published(), timeout_s=10)
    assert correlator.error is None, correlator.error

    assert [event.kind for event in surroundings.live()] == ["opened"]


def test_events_left_in_the_live_outbox_are_sent_after_a_restart(
    surroundings: Surroundings,
) -> None:
    surroundings.send(window(ORDERS, minute=1))
    surroundings.run_until(lambda: surroundings.events() != [] and surroundings.published())
    # As if it had crashed after storing the event, before the topic confirmed it.
    surroundings.database.execute("UPDATE incidents.incident_events SET published_at = NULL")

    surroundings.run_until(surroundings.published)

    assert [(event.event_id, event.kind) for event in surroundings.live()] == [
        (1, "opened"),
        (1, "opened"),  # at least once: the API drops the repeat by event_id
    ]


def titles(discord: FakeDiscord) -> list[str]:
    return [one["title"] for body in discord.messages() for one in body["embeds"]]


def test_incident_events_reach_the_discord_webhook(surroundings: Surroundings) -> None:
    first = window(ORDERS, minute=1, errors=2)
    surroundings.send(first, window(PAYMENTS, minute=2, lines=0), T0 + 6 * MINUTE)

    with FakeDiscord() as discord:
        surroundings.run_until(
            lambda: surroundings.notifications() == ["sent"] * 3,
            discord_webhook_url=discord.url,
            notify_every_s=1,
        )

    assert titles(discord) == [
        "Incident opened: major", "Incident escalated: critical", "Incident resolved"
    ]  # fmt: skip
    posted = discord.posted[0]
    assert posted.query == {"wait": ["true"]}
    assert posted.body["allowed_mentions"] == {"parse": []}
    footers = {one["footer"]["text"] for body in discord.messages() for one in body["embeds"]}
    assert footers == {f"incident {first.anomaly_id}"}


def test_events_left_in_the_outbox_are_sent_after_a_restart(
    surroundings: Surroundings,
) -> None:
    surroundings.send(window(ORDERS, minute=1), T0 + 6 * MINUTE)
    surroundings.run_until_read()  # no webhook set: incidents are only logged
    assert surroundings.notifications() == [None, None]

    with FakeDiscord() as discord:
        surroundings.run_until(
            lambda: surroundings.notifications() == ["sent", "sent"],
            discord_webhook_url=discord.url,
        )

    assert titles(discord) == ["Incident opened: minor", "Incident resolved"]


def test_a_refused_webhook_stops_the_notifier_not_the_correlator(
    surroundings: Surroundings, caplog: pytest.LogCaptureFixture
) -> None:
    configure_logging(SERVICE)  # lines as log records, whichever test ran before
    surroundings.send(window(ORDERS, minute=1), T0 + 6 * MINUTE)

    with FakeDiscord() as discord:
        wrong = discord.url.replace(TOKEN, "a-deleted-webhook")
        surroundings.run_until(
            lambda: (
                len(discord.posted) == 1
                and [row["status"] for row in surroundings.incidents()] == ["resolved"]
            ),
            discord_webhook_url=wrong,
        )

    assert surroundings.notifications() == [None, None]  # kept for a fixed URL
    # The log records themselves: which stdout the JSON lines go to depends on pytest's
    # capture.
    assert any("notifications stopped" in str(record.msg) for record in caplog.records)
