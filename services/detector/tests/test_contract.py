"""The detector's side of the message contracts (ADR 0027, 0078), as contracts/parties.json
names it: it reads logs.parsed's lines and log-ingestor's progress markers, and writes
anomalies and its own progress markers (ADR 0040).

Reading goes through `judge`, the loop's own step from Kafka messages to the core, with
a core that keeps what it is given. Writing goes through `publish` and `send_progress`,
with a producer that keeps what it is given, checked with jsonschema on the schema files.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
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
from detector.config import Settings
from detector.detect import ONE_SOURCE, Detector, Finding, WindowScore
from detector.lines import Line, from_event
from detector.runner import judge, publish, send_progress
from detector.store import CHUNK
from detector.training import TrainingMinute
from detector.verdicts import anomaly_of
from detector_testing import PAYMENTS, SEEN, T0, models, trace_anomaly, window_score
from py_common.contracts import Anomaly, IngestProgress, ParsedLogEvent

pytestmark = pytest.mark.contract

PARTY = "detector"
# Where it reads and sends, unless told otherwise: the table's topics.
READS_FROM: str = Settings.model_fields["parsed_topic"].default
SENDS_TO: str = Settings.model_fields["anomalies_topic"].default


# ---------------------------------------------------------------- what it reads


class Core(Detector):
    """The detector's core, keeping what `judge` gives it instead of judging it."""

    def __init__(self) -> None:
        super().__init__(models(), sources=["0"])
        self.given: list[tuple[str, object]] = []

    def add(self, line: Line, source: str = ONE_SOURCE) -> list[Finding]:
        self.given.append(("line", line))
        return []

    def progress(self, source: str, latest: datetime) -> list[Finding]:
        self.given.append(("marker", latest))
        return []


#: What the core must be given for a message of each schema it reads.
GIVEN: dict[str, Callable[[bytes], tuple[str, object]]] = {
    "logs.parsed": lambda value: (
        "line",
        from_event(ParsedLogEvent.model_validate_json(value, strict=True)),
    ),
    "logs.parsed.progress": lambda value: (
        "marker",
        IngestProgress.model_validate_json(value, strict=True).latest,
    ),
}


def judged(delivery: Delivery) -> Core:
    core = Core()
    assert judge(core, [delivery.message()]) == []
    return core


def skipped() -> float:
    return REGISTRY.get_sample_value("detector_invalid_messages_total") or 0.0


def test_the_table_names_what_it_reads_where_it_reads_it() -> None:
    assert sorted(GIVEN) == sorted(reads(PARTY))
    assert {contracts()[schema].topic for schema in reads(PARTY)} == {READS_FROM}


@pytest.mark.parametrize("delivery", to_read(PARTY), ids=str)
def test_it_reads_every_valid_example(delivery: Delivery) -> None:
    assert judged(delivery).given == [GIVEN[delivery.contract.schema](delivery.value)]


@pytest.mark.parametrize("delivery", to_refuse(PARTY), ids=str)
def test_it_skips_every_invalid_example_and_counts_it(delivery: Delivery) -> None:
    before = skipped()

    assert judged(delivery).given == []
    assert skipped() == before + 1


def test_it_skips_the_topics_other_messages() -> None:
    # None today: it reads both of logs.parsed's messages.
    for delivery in to_skip(PARTY):
        assert judged(delivery).given == [], str(delivery)


# ---------------------------------------------------------------- what it writes


class Outbox:
    """The detector's anomalies table as the loop sees it: every anomaly not sent yet."""

    def __init__(self, anomalies: Sequence[Anomaly]) -> None:
        self._waiting = list(anomalies)

    def save(
        self,
        scores: Sequence[WindowScore],
        found: Sequence[Anomaly],
        scored_at: datetime,
        training: Sequence[TrainingMinute] = (),
    ) -> int:
        raise AssertionError("publish stores nothing")

    def unpublished(self, limit: int = CHUNK) -> list[Anomaly]:
        return self._waiting[:limit]

    def mark_published(self, anomaly_ids: Sequence[str], published_at: datetime) -> None:
        self._waiting = [a for a in self._waiting if a.anomaly_id not in anomaly_ids]


def anomalies() -> list[Sent]:
    """A window, a silent service's window from a model in a folder, and a trace."""
    silent = window_score(service=PAYMENTS, lines=0, errors=0, unseen=(), model_version=None)
    made = [
        anomaly_of(window_score(), SEEN),
        anomaly_of(silent, SEEN),
        anomaly_of(trace_anomaly(), SEEN),
    ]
    producer = Producer()
    sent = publish(Outbox([a for a in made if a is not None]), producer, SENDS_TO)
    assert sent == len(made)
    return producer.sent


def markers() -> list[Sent]:
    producer = Producer()
    send_progress(producer, SENDS_TO, T0)
    return producer.sent


WRITTEN: dict[str, Callable[[], list[Sent]]] = {
    "anomalies": anomalies,
    "anomalies.progress": markers,
}


def test_the_table_names_what_it_writes() -> None:
    assert sorted(WRITTEN) == sorted(writes(PARTY))


@pytest.mark.parametrize("schema", writes(PARTY))
def test_what_it_writes_keeps_the_contract(schema: str) -> None:
    check_written(schema, WRITTEN[schema]())


def test_its_marker_says_how_far_it_judged() -> None:
    [marker] = markers()

    assert json.loads(marker.value) == {"judged_until": "2026-12-21T10:00:00Z"}
