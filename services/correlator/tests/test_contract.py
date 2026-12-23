"""The correlator's side of the message contracts (ADR 0027, 0078), as contracts/parties.json
names it: it reads anomalies and the detector's progress markers (ADR 0040), and writes
events.live (ADR 0055).

Reading goes through `correlate`, the loop's own step from Kafka messages to the core,
with a core that keeps what it is given. Writing goes through the `Publisher`, with a
producer that keeps what it is given, checked with jsonschema on the schema files.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Sequence
from datetime import datetime

import pytest
from prometheus_client import REGISTRY

from contracts_testing import (
    Delivery,
    Producer,
    Sent,
    check_written,
    contracts,
    reads,
    to_read,
    to_refuse,
    to_skip,
    writes,
)
from correlator.config import Settings
from correlator.correlate import Changes, Correlator
from correlator.discord import Notice
from correlator.live import Publisher
from correlator.runner import correlate
from correlator_testing import MINUTE, NOW, ORDERS, PAYMENTS, T0, window
from py_common.contracts import Anomaly, DetectorProgress

pytestmark = pytest.mark.contract

PARTY = "correlator"
# Where it reads and sends, unless told otherwise: the table's topics.
READS_FROM: str = Settings.model_fields["anomalies_topic"].default
SENDS_TO: str = Settings.model_fields["live_topic"].default


# ---------------------------------------------------------------- what it reads


class Core(Correlator):
    """The correlator's core, keeping what `correlate` gives it instead of correlating."""

    def __init__(self) -> None:
        super().__init__(clock=lambda: NOW)
        self.given: list[tuple[str, object]] = []

    def add(self, anomaly: Anomaly) -> None:
        self.given.append(("anomaly", anomaly))

    def progress(self, judged_until: datetime) -> None:
        self.given.append(("marker", judged_until))


class NothingTaken:
    """The store: no anomaly taken before."""

    def known(self, anomaly_ids: Collection[str]) -> set[str]:
        return set()

    def save(self, changes: Changes) -> None:
        raise AssertionError("correlate stores nothing")


#: What the core must be given for a message of each schema it reads.
GIVEN: dict[str, Callable[[bytes], tuple[str, object]]] = {
    "anomalies": lambda value: ("anomaly", Anomaly.model_validate_json(value, strict=True)),
    "anomalies.progress": lambda value: (
        "marker",
        DetectorProgress.model_validate_json(value, strict=True).judged_until,
    ),
}


def correlated(delivery: Delivery) -> Core:
    core = Core()
    correlate(core, NothingTaken(), [delivery.message()])
    return core


def skipped() -> float:
    return REGISTRY.get_sample_value("correlator_invalid_messages_total") or 0.0


def test_the_table_names_what_it_reads_where_it_reads_it() -> None:
    assert sorted(GIVEN) == sorted(reads(PARTY))
    assert {contracts()[schema].topic for schema in reads(PARTY)} == {READS_FROM}


@pytest.mark.parametrize("delivery", to_read(PARTY), ids=str)
def test_it_reads_every_valid_example(delivery: Delivery) -> None:
    assert correlated(delivery).given == [GIVEN[delivery.contract.schema](delivery.value)]


@pytest.mark.parametrize("delivery", to_refuse(PARTY), ids=str)
def test_it_skips_every_invalid_example_and_counts_it(delivery: Delivery) -> None:
    before = skipped()

    assert correlated(delivery).given == []
    assert skipped() == before + 1


def test_it_skips_the_topics_other_messages() -> None:
    # None today: it reads both of the anomalies topic's messages.
    for delivery in to_skip(PARTY):
        assert correlated(delivery).given == [], str(delivery)


# ---------------------------------------------------------------- what it writes


class Outbox:
    """The live outbox as the publisher sees it: every event not sent yet."""

    def __init__(self, notices: Sequence[Notice]) -> None:
        self._waiting = list(notices)

    def unpublished(self, limit: int) -> list[Notice]:
        return self._waiting[:limit]

    def mark_published(self, event_ids: Sequence[int], at: datetime) -> None:
        self._waiting = [n for n in self._waiting if n.event_id not in event_ids]


def events() -> list[Sent]:
    """An incident opened and escalated (a silent service: critical), sent while it is
    open (no `resolved_at` yet), then resolved. Each batch's events are sent before the
    core goes on, as the loop does: they carry the incident as it is then."""
    core, producer = Correlator(clock=lambda: NOW), Producer()

    def send(changes: Changes, first: int) -> None:
        notices = [Notice(n, event, changes.incidents[event.incident_id])
                   for n, event in enumerate(changes.events, start=first)]  # fmt: skip
        Publisher(Outbox(notices), producer, SENDS_TO, clock=lambda: NOW)()

    core.add(window(ORDERS, minute=1, errors=3))
    core.add(window(PAYMENTS, minute=2, lines=0))
    send(core.take(), first=1)
    core.progress(T0 + 10 * MINUTE)  # long past the last anomaly's end: resolved
    send(core.take(), first=3)
    sent = [json.loads(one.value) for one in producer.sent]
    assert [(e["kind"], e["incident"]["resolved_at"] is None) for e in sent] == [
        ("opened", True),
        ("escalated", True),
        ("resolved", False),
    ]
    return producer.sent


WRITTEN: dict[str, Callable[[], list[Sent]]] = {"events.live": events}


def test_the_table_names_what_it_writes() -> None:
    assert sorted(WRITTEN) == sorted(writes(PARTY))


@pytest.mark.parametrize("schema", writes(PARTY))
def test_what_it_writes_keeps_the_contract(schema: str) -> None:
    check_written(schema, WRITTEN[schema]())
