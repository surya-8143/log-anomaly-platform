"""From logs.raw messages (OTLP JSON) to flat events with stable IDs."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from ingestor_testing import SHOP_PAYMENTS, T0, message, record
from log_ingestor.events import UNKNOWN_SERVICE, NotOtlpJsonError, decode


def test_a_real_collector_message_becomes_flat_events() -> None:
    decoded = decode(SHOP_PAYMENTS)

    assert decoded.rejected_records == 0
    assert [event.message for event in decoded.events] == [
        "payment authorized",
        "request completed",
        "payment captured",
        "request completed",
    ]
    first = decoded.events[0]
    assert first.service == "shop-payments"
    assert first.severity == "info"
    assert first.time == datetime(2026, 12, 15, 21, 55, 15, 293_000, tzinfo=UTC)
    assert first.trace_id == "1c620e2169496073305d7c8a60694872"
    assert first.span_id == "4dc5e2cd180897f1"
    assert first.stream == "stdout"
    # Plain values; log.iostream became `stream`; 61048.0 is an integer again.
    assert first.attributes == {
        "request_id": "7679d827-27d7-409b-961f-d9cc3746cdee",
        "amount_cents": 61048,
        "payment_id": "pay_Z523E7O4EQ3QEP37CTKEDXDVFO",
        "order_id": "19eb93b6-d408-490b-8ce4-211bc1df3cff",
    }
    assert isinstance(first.attributes["amount_cents"], int)


def test_every_otlp_value_kind_is_unwrapped() -> None:
    raw = record("checkout failed", status=502, ratio=0.25, retried=True, tags=["a", 1])
    raw["attributes"] += [
        {"key": "attempts", "value": {"intValue": "3"}},  # 64-bit integers travel as text
        {"key": "blob", "value": {"bytesValue": "AAE="}},
        {"key": "empty", "value": {}},
        {
            "key": "err",
            "value": {
                "kvlistValue": {
                    "values": [
                        {"key": "type", "value": {"stringValue": "TimeoutError"}},
                        {"key": "message", "value": {"stringValue": "deadline exceeded"}},
                    ]
                }
            },
        },
    ]

    [event] = decode(message("shop-orders", raw)).events

    assert event.attributes == {
        "status": 502,
        "ratio": 0.25,
        "retried": True,
        "tags": ["a", 1],
        "attempts": 3,
        "blob": "AAE=",
        "empty": None,
        "err": {"type": "TimeoutError", "message": "deadline exceeded"},
    }


@pytest.mark.parametrize(
    ("number", "stored"),
    [
        (float("nan"), "nan"),  # Postgres cannot store NaN or infinity in JSON
        (float("inf"), "inf"),
        (2.0**60, 2.0**60),  # too big to be exact as an integer: left a float
        (-3.0, -3),
    ],
)
def test_numbers_postgres_can_store(number: float, stored: object) -> None:
    raw = record("x")
    raw["attributes"].append({"key": "n", "value": {"doubleValue": number}})

    [event] = decode(message("shop-orders", raw)).events

    assert event.attributes["n"] == stored
    assert json.dumps(event.attributes, allow_nan=False)  # valid JSON for JSONB


def test_the_same_line_always_gets_the_same_id() -> None:
    first = decode(SHOP_PAYMENTS).events
    again = decode(SHOP_PAYMENTS).events

    assert [event.event_id for event in first] == [event.event_id for event in again]
    assert len({event.event_id for event in first}) == 4  # two "request completed" differ
    assert all(len(event.event_id) == 32 for event in first)


def test_the_id_does_not_depend_on_field_order() -> None:
    one = record("order paid", order_id="o-1", total=10)
    other = record("order paid", total=10, order_id="o-1")

    [a] = decode(message("shop-orders", one)).events
    [b] = decode(message("shop-orders", other)).events

    assert a.event_id == b.event_id


@pytest.mark.parametrize(
    "change",
    [
        {"time_ns": T0 + 1_000_000},
        {"level": "warn"},
        {"msg": "order failed"},
        {"order_id": "o-2"},
        {"trace_id": "0" * 31 + "1"},
        {"stream": "stderr"},
    ],
)
def test_any_difference_gives_another_id(change: dict[str, Any]) -> None:
    base: dict[str, Any] = {"msg": "order paid", "order_id": "o-1"}
    [a] = decode(message("shop-orders", record(**base))).events
    [b] = decode(message("shop-orders", record(**{**base, **change}))).events

    assert a.event_id != b.event_id


def test_the_service_is_part_of_the_id() -> None:
    [a] = decode(message("shop-orders", record("service started"))).events
    [b] = decode(message("shop-payments", record("service started"))).events

    assert a.event_id != b.event_id


def test_a_record_without_its_own_time_takes_the_time_it_was_read() -> None:
    raw = record("x")
    del raw["timeUnixNano"]

    [event] = decode(message("shop-orders", raw)).events

    assert event.time_unix_nano == T0 + 100_000_000


def test_a_record_without_any_time_is_skipped_and_counted() -> None:
    no_time = record("x")
    del no_time["timeUnixNano"], no_time["observedTimeUnixNano"]

    decoded = decode(message("shop-orders", no_time, record("y")))

    assert [event.message for event in decoded.events] == ["y"]
    assert decoded.rejected_records == 1


def test_a_line_that_was_not_json_keeps_its_text_and_has_no_level() -> None:
    # The Collector leaves such a line whole in the body, without a severity.
    raw = record("panic: runtime error: index out of range", level=None, stream="stderr")

    [event] = decode(message("shop-payments", raw)).events

    assert event.message == "panic: runtime error: index out of range"
    assert event.severity is None
    assert event.stream == "stderr"


@pytest.mark.parametrize("iostream", ["stdin", "", "STDOUT"])
def test_a_stream_other_than_stdout_or_stderr_is_unknown(iostream: str) -> None:
    [event] = decode(message("shop-orders", record("x", stream=iostream))).events

    assert event.stream is None


def test_a_resource_without_a_service_name() -> None:
    payload = json.dumps(
        {"resourceLogs": [{"scopeLogs": [{"logRecords": [record("x")]}]}]}
    ).encode()

    [event] = decode(payload).events

    assert event.service == UNKNOWN_SERVICE


@pytest.mark.parametrize(
    "payload",
    [b"not json", b"[]", b'{"resourceSpans": []}', b'{"resourceLogs": {}}', b"\xff\xfe"],
)
def test_a_message_that_is_not_otlp_json_logs(payload: bytes) -> None:
    with pytest.raises(NotOtlpJsonError):
        decode(payload)


def test_text_postgres_would_refuse_is_replaced() -> None:
    # One such line, stored as is, would fail its batch again at every restart.
    fields: dict[str, Any] = {"key\x00": "half \ud800 pair"}
    raw = record("bad\x00byte", **fields)

    [event] = decode(message("shop-orders", raw)).events

    assert event.message == "bad\N{REPLACEMENT CHARACTER}byte"
    assert event.attributes == {
        "key\N{REPLACEMENT CHARACTER}": "half \N{REPLACEMENT CHARACTER} pair"
    }


def test_ids_and_names_that_would_not_fit_their_columns() -> None:
    raw = record("x", level="x" * 40, trace_id="not-a-trace-id", span_id="ABCDEF0123456789")

    [event] = decode(message("s" * 100, raw)).events

    assert event.service == "s" * 64
    assert event.severity == "x" * 16
    assert event.trace_id is None
    assert event.span_id is None  # OTLP JSON writes IDs in lowercase
