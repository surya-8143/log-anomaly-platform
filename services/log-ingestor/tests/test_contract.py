"""Writer side of the logs.parsed contract (ADR 0027): whatever log-ingestor reads, what it
sends keeps contracts/logs.parsed.schema.json and names no field the contract does not.

The check is jsonschema on the schema file, not the model the ingestor builds its
messages with: if the generated model were wrong, these tests would still see it.
"""

import json
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from contracts_testing import errors, undeclared_fields
from ingestor_testing import SHOP_PAYMENTS, message, record
from log_ingestor.events import LogEvent, decode
from log_ingestor.ingest import BatchResult, Ingestor
from log_ingestor.templates import Templates

TOPIC = "logs.parsed"


class NoStore:
    """Takes every batch and stores nothing: these tests are about what is sent."""

    def save_batch(
        self, events: list[tuple[LogEvent, int]], templates: dict[int, str], state: bytes | None
    ) -> int:
        return len(events)


def sent(result: BatchResult) -> list[dict[str, Any]]:
    """The logs.parsed messages of a batch, as JSON readers get them."""
    messages: list[dict[str, Any]] = [json.loads(p.to_json()) for p in result.parsed]
    return messages


def test_a_real_batch_keeps_the_contract() -> None:
    messages = sent(Ingestor(NoStore(), Templates()).process([SHOP_PAYMENTS]))

    assert len(messages) == 4
    for one in messages:
        assert errors(TOPIC, one) == []
        assert undeclared_fields(TOPIC, one) == set()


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


@given(service=TEXT, batch=st.lists(records(), min_size=1, max_size=4))
def test_whatever_it_reads_what_it_sends_keeps_the_contract(
    service: str, batch: list[dict[str, Any]]
) -> None:
    payload = message(service, *batch)

    messages = sent(Ingestor(NoStore(), Templates()).process([payload]))

    # Every line that could be read is sent: none was held back as breaking the contract.
    assert len(messages) == len(decode(payload).events)
    for one in messages:
        assert errors(TOPIC, one) == []
        assert undeclared_fields(TOPIC, one) == set()
