"""log-ingestor's side of the message contracts (ADR 0027, 0078), as contracts/parties.json
names it: it writes logs.parsed's lines and their progress markers (ADR 0039), and reads
no contract (logs.raw is the Collector's OTLP JSON).

What it sends is checked with jsonschema on the schema files, not with the models it
builds its messages from: if a generated model were wrong, these tests would still see
it. The loop is the real one, with a producer that keeps what it is given.
"""

import json
import threading
from collections.abc import Callable
from typing import Any, Literal

import pytest
from confluent_kafka import Message, TopicPartition
from hypothesis import given
from hypothesis import strategies as st

from contracts_testing import (
    Producer,
    Sent,
    check_written,
    errors,
    reads,
    undeclared_fields,
    writes,
)
from ingestor_testing import SHOP_PAYMENTS, message, record
from log_ingestor.config import Settings
from log_ingestor.events import LogEvent, decode
from log_ingestor.ingest import BatchResult, Ingestor
from log_ingestor.runner import loop
from log_ingestor.templates import Templates

pytestmark = pytest.mark.contract

PARTY = "log-ingestor"
# Where it sends, unless told otherwise: the table's topic, so the default is checked too.
TOPIC: str = Settings.model_fields["parsed_topic"].default


class NoStore:
    """Takes every batch and stores nothing: these tests are about what is sent."""

    def save_batch(
        self, events: list[tuple[LogEvent, int]], templates: dict[int, str], state: bytes | None
    ) -> int:
        return len(events)


class OneBatch:
    """logs.raw with one batch in it; stops the loop once that batch is read."""

    def __init__(self, payloads: list[bytes], stop: threading.Event) -> None:
        self._batch = [Message(topic="logs.raw", value=payload) for payload in payloads]
        self._stop = stop

    def consume(self, num_messages: int, timeout: float) -> list[Message]:
        batch, self._batch = self._batch, []
        if not batch:
            self._stop.set()
        return batch

    def commit(self, *, asynchronous: Literal[False]) -> list[TopicPartition]:
        return []


def sent_for(*payloads: bytes) -> list[Sent]:
    """What the loop sends for one batch read from logs.raw, logs.parsed's 3 partitions
    each getting a marker."""
    producer, stop = Producer(), threading.Event()
    settings = Settings(parsed_topic=TOPIC, batch_wait_ms=1)
    ingestor = Ingestor(NoStore(), Templates())
    loop(settings, ingestor, OneBatch(list(payloads), stop), producer, stop, partitions=(0, 1, 2))
    return producer.sent


WRITTEN: dict[str, Callable[[], list[Sent]]] = {
    # A reader tells the two apart by the headers alone, so these tests do too.
    "logs.parsed": lambda: [one for one in sent_for(SHOP_PAYMENTS) if not one.headers],
    "logs.parsed.progress": lambda: [one for one in sent_for(SHOP_PAYMENTS) if one.headers],
}


def test_the_table_names_what_it_writes_and_reads() -> None:
    assert sorted(WRITTEN) == sorted(writes(PARTY))
    assert reads(PARTY) == []


@pytest.mark.parametrize("schema", writes(PARTY))
def test_what_it_writes_keeps_the_contract(schema: str) -> None:
    check_written(schema, WRITTEN[schema]())


def test_a_batch_is_its_lines_then_a_marker_in_every_partition() -> None:
    sent = sent_for(SHOP_PAYMENTS)

    assert [bool(one.headers) for one in sent] == [False] * 4 + [True] * 3


# ---------------------------------------------------------------- any input at all
# Any character, also NUL and half of a UTF-16 pair (Hypothesis leaves those out unless
# asked), which Postgres and some readers refuse.
TEXT = st.text(st.characters(exclude_categories=()), max_size=20)
JSON_VALUES = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(-(2**63), 2**63 - 1)
    | st.floats()  # NaN and infinity too
    | TEXT,
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(TEXT, inner, max_size=3),
    max_leaves=8,
)
HEX = "0123456789abcdef"
NAMED = {"msg", "time_ns", "level", "trace_id", "span_id", "stream"}  # record()'s own


@st.composite
def records(draw: st.DrawFn) -> dict[str, Any]:
    """One OTLP log record as the Collector could write it, odd values included."""
    fields = draw(st.dictionaries(TEXT.filter(lambda k: k not in NAMED), JSON_VALUES, max_size=4))
    return record(
        draw(TEXT),
        time_ns=draw(st.integers(1, 4_102_444_800 * 10**9)),  # up to the year 2100
        level=draw(st.none() | TEXT),
        trace_id=draw(st.none() | TEXT | st.text(HEX, min_size=32, max_size=32)),
        span_id=draw(st.none() | TEXT | st.text(HEX, min_size=16, max_size=16)),
        stream=draw(st.sampled_from(["stdout", "stderr"]) | TEXT),
        **fields,
    )


def lines(result: BatchResult) -> list[dict[str, Any]]:
    """The logs.parsed messages of a batch, as JSON readers get them."""
    messages: list[dict[str, Any]] = [json.loads(p.to_json()) for p in result.parsed]
    return messages


@given(service=TEXT, batch=st.lists(records(), min_size=1, max_size=4))
def test_whatever_it_reads_what_it_sends_keeps_the_contract(
    service: str, batch: list[dict[str, Any]]
) -> None:
    payload = message(service, *batch)

    messages = lines(Ingestor(NoStore(), Templates()).process([payload]))

    # Every line that could be read is sent: none was held back as breaking the contract.
    assert len(messages) == len(decode(payload).events)
    for one in messages:
        assert errors("logs.parsed", one) == []
        assert undeclared_fields("logs.parsed", one) == set()
