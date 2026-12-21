"""The whole correlator (runner.serve) against a real Redpanda and Postgres: anomalies and
progress markers on the topic become incidents in platform-db, the same ones the core
makes of them; a restart carries on with the open incident and drops repeats; it refuses
a topic whose markers could pass the anomalies they cover; and incident events reach a
(fake) Discord webhook over HTTP, from the outbox, even across a restart."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest

from correlator.config import Settings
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
from py_common.contracts import Anomaly

GROUP = "correlator"


@dataclass(frozen=True)
class Surroundings:
    """The correlator's surroundings in one test: its topic, Redpanda, Postgres."""

    kafka: Kafka
    database: Database
    topic: str

    def settings(self, **changes: Any) -> Settings:
        values: dict[str, Any] = {
            "kafka_brokers": self.kafka.brokers,
            "anomalies_topic": self.topic,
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
    surroundings = Surroundings(kafka, database, f"anomalies.{uuid.uuid4().hex[:8]}")
    kafka.create_topics(surroundings.topic, partitions=1)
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
    # The log records themselves: which stdout the JSON lines go to depends on the tests
    # that configured logging before this one.
    assert any("notifications stopped" in str(record.msg) for record in caplog.records)
