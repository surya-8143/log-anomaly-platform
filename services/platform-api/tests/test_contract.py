"""platform-api's side of the message contracts (ADR 0027, 0078), as contracts/parties.json
names it: the live feed reads every topic people watch (ADR 0056), and sends each
message on to the dashboard as a frame, `{"type": ..., "data": ...}`. It writes nothing
to Kafka.

Reading goes through `feed.read`, which the Kafka reader calls for each message. Each
frame's data is checked with jsonschema on the schema files: what the dashboard gets
keeps the contract too, and names no field the contract does not.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

import pytest
from prometheus_client import REGISTRY
from pydantic import BaseModel

from contracts_testing import (
    Delivery,
    contracts,
    errors,
    frame_parties,
    reads,
    to_read,
    to_refuse,
    to_skip,
    undeclared_fields,
    writes,
)
from platform_api.config import Settings
from platform_api.feed import Channel, read
from py_common.contracts import Anomaly, DetectorProgress, IncidentEvent, ParsedLogEvent

pytestmark = pytest.mark.contract

PARTY = "platform-api"


def _default(field: str) -> str:
    topic: str = Settings.model_fields[field].default
    return topic


# Each topic's channel, by the topics it reads unless told otherwise (app.py).
CHANNELS: Mapping[str, Channel] = {
    _default("live_logs_topic"): "logs",
    _default("live_anomalies_topic"): "anomalies",
    _default("live_events_topic"): "incidents",
}
#: The model each schema it reads is made into before it is framed.
MODELS: Mapping[str, type[BaseModel]] = {
    "logs.parsed": ParsedLogEvent,
    "anomalies": Anomaly,
    "anomalies.progress": DetectorProgress,
    "events.live": IncidentEvent,
}


def counted(channel: Channel, outcome: str) -> float:
    labels = {"channel": channel, "outcome": outcome}
    return REGISTRY.get_sample_value("platform_api_live_messages_total", labels) or 0.0


def channel_of(delivery: Delivery) -> Channel:
    return CHANNELS[delivery.contract.topic]


def test_the_table_names_what_it_reads_where_it_reads_it() -> None:
    assert sorted(MODELS) == sorted(reads(PARTY))
    assert {contracts()[schema].topic for schema in reads(PARTY)} == set(CHANNELS)
    assert writes(PARTY) == []


def test_it_frames_what_it_reads_and_nothing_else() -> None:
    writers, _ = frame_parties()
    assert writers == (PARTY,)
    framed = {c.schema for c in contracts().values() if c.frame is not None}
    assert framed == set(reads(PARTY))


@pytest.mark.parametrize("delivery", to_read(PARTY), ids=str)
def test_it_frames_every_valid_example_as_its_contract_says(delivery: Delivery) -> None:
    schema = delivery.contract.schema
    item = read(channel_of(delivery), delivery.value, delivery.headers)

    assert item is not None
    sent = json.loads(item.text)
    assert set(sent) == {"type", "data"}
    assert sent["type"] == delivery.contract.frame
    # What the dashboard gets keeps the contract, without the fields it does not name...
    assert errors(schema, sent["data"]) == []
    assert undeclared_fields(schema, sent["data"]) == set()
    # ...and is the message it read.
    model = MODELS[schema]
    assert model.model_validate_json(json.dumps(sent["data"]), strict=True) == (
        model.model_validate_json(delivery.value, strict=True)
    )


@pytest.mark.parametrize("delivery", to_refuse(PARTY), ids=str)
def test_it_skips_every_invalid_example_and_counts_it(delivery: Delivery) -> None:
    channel = channel_of(delivery)
    before = counted(channel, "broken")

    assert read(channel, delivery.value, delivery.headers) is None
    assert counted(channel, "broken") == before + 1


@pytest.mark.parametrize("delivery", to_skip(PARTY), ids=str)
def test_it_skips_the_topics_other_messages(delivery: Delivery) -> None:
    channel = channel_of(delivery)
    before = counted(channel, "skipped")

    assert read(channel, delivery.value, delivery.headers) is None
    assert counted(channel, "skipped") == before + 1
