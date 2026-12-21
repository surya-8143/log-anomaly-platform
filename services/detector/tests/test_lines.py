"""A line's key and attributes, read as ``logad export`` reads them (ADR 0032, 0035)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import polars as pl
import pytest

from contracts_testing import Example, examples
from detector.lines import Line, from_event, line_from
from logad.shop import READ_COLUMNS, with_keys
from py_common.contracts import ParsedLogEvent

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


def read(attributes: dict[str, Any], **fields: Any) -> Line:
    values: dict[str, Any] = {
        "event_id": "a" * 32,
        "time": T0,
        "service": "shop-orders",
        "severity": "info",
        "template": "request completed",
        "trace_id": None,
    }
    return line_from(**{**values, **fields}, attributes=attributes)


def parsed(example: Example) -> ParsedLogEvent:
    """An example message as a reader of logs.parsed gets it."""
    return ParsedLogEvent.model_validate_json(json.dumps(example.message), strict=True)


def logad_key(line: Line) -> str:
    """The key ``logad export`` gives the same line."""
    row = {name: getattr(line, name, None) for name in READ_COLUMNS}
    row["template_id"] = 1
    frame = pl.DataFrame([row], schema=READ_COLUMNS, orient="row")
    key: str = with_keys(frame).get_column("key").item()
    return key


@pytest.mark.parametrize(
    ("fields", "attributes", "key"),
    [
        ({}, {}, "shop-orders | info | request completed"),
        ({"severity": None}, {}, "shop-orders | - | request completed"),
        (
            {},
            {"method": "POST", "route": "/orders", "status_code": 201.0},
            "shop-orders | info | request completed | POST /orders 201",
        ),
        (
            {},
            {"route": "/orders"},
            "shop-orders | info | request completed | - /orders -",
        ),
        # A method or status code without a route is not a request.
        ({}, {"method": "GET", "status_code": 200}, "shop-orders | info | request completed"),
        (
            {"severity": "error", "template": "payment failed <*>"},
            {"route": "/payments/authorize", "method": "POST", "status_code": 503},
            "shop-orders | error | payment failed <*> | POST /payments/authorize 503",
        ),
    ],
)
def test_the_key_is_the_one_logad_builds(
    fields: dict[str, Any], attributes: dict[str, Any], key: str
) -> None:
    line = read(attributes, **fields)

    assert line.key == key
    assert logad_key(line) == key


@pytest.mark.parametrize(
    ("value", "status"),
    [
        (201, 201),
        (201.0, 201),
        (201.5, 202),  # half away from zero, as Postgres rounds numeric
        (200.5, 201),  # not to even, as Python's round would
        (-0.5, -1),
        (499.4999, 499),
        (1e2, 100),
        ("201", None),  # text is not a number
        (True, None),  # JSON true is not a number, though Python's True is an int
        (None, None),
        ([201], None),
        (float("nan"), None),
        (float("inf"), None),
    ],
)
def test_a_status_code_is_read_as_the_exports_sql_reads_it(value: Any, status: int | None) -> None:
    line = read({"route": "/orders", "status_code": value})

    assert line.status_code == status


@pytest.mark.parametrize(
    ("value", "duration"),
    [(12, 12.0), (12.5, 12.5), ("12", None), (False, None), (None, None), ({}, None)],
)
def test_a_duration_must_be_a_number(value: Any, duration: float | None) -> None:
    assert read({"route": "/", "duration_ms": value}).duration_ms == duration


@pytest.mark.parametrize("value", [1, 1.5, True, None, ["/orders"], {"path": "/orders"}])
def test_a_method_or_route_must_be_text(value: Any) -> None:
    line = read({"method": value, "route": value})

    assert line.method is None
    assert line.route is None
    assert not line.is_request


def test_a_time_is_kept_in_utc_and_must_carry_its_zone() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))

    line = read({}, time=datetime(2026, 12, 21, 15, 30, tzinfo=ist))

    assert line.time == T0
    assert line.time.tzinfo == UTC
    with pytest.raises(ValueError, match="time zone"):
        read({}, time=datetime(2026, 12, 21, 10, 0))


@pytest.mark.parametrize(
    ("severity", "status", "error", "warning", "server_error"),
    [
        ("info", 200, False, False, False),
        ("warn", 402, False, True, False),
        ("error", 503, True, False, True),
        ("fatal", None, True, False, False),
        ("info", 500, False, False, True),  # a 500 counts whatever its level
        ("debug", 499, False, False, False),
        (None, None, False, False, False),
    ],
)
def test_errors_warnings_and_server_errors_are_counted_as_the_export_counts_them(
    severity: str | None, status: int | None, error: bool, warning: bool, server_error: bool
) -> None:
    line = read({"route": "/orders", "status_code": status}, severity=severity)

    assert (line.is_error, line.is_warning, line.is_server_error) == (error, warning, server_error)


def test_a_server_error_needs_a_route() -> None:
    assert not read({"status_code": 503}, severity="error").is_server_error


@pytest.mark.parametrize("example", examples("logs.parsed", "valid"), ids=lambda e: e.name)
def test_every_valid_logs_parsed_example_becomes_a_line(example: Example) -> None:
    event = parsed(example)

    line = from_event(event)

    assert line.event_id == event.event_id
    assert line.time == event.time
    assert line.time.tzinfo == UTC
    assert line.trace_id == event.trace_id
    assert line.template == event.template
    assert line.key.startswith(f"{event.service} | {event.severity or '-'} | {event.template}")


def test_a_request_message_becomes_a_request_line() -> None:
    (example,) = (e for e in examples("logs.parsed", "valid") if e.name == "request-completed")
    line = from_event(parsed(example))

    assert line.key == "shop-storefront | info | request completed | POST /checkout 201"
    assert line.duration_ms == 88.95
    assert line.is_request
