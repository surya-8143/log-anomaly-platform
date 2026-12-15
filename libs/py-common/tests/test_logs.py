"""The shared JSON log line (ADR 0014, ADR 0017)."""

import io
import json
import logging
import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import structlog
from opentelemetry import trace

from py_common.logs import configure_logging, get_logger

ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")

Lines = Callable[[], list[dict[str, Any]]]


@pytest.fixture
def lines() -> Iterator[Lines]:
    """Log lines written during the test, parsed."""
    stream = io.StringIO()
    configure_logging("test-service", "debug", stream)
    yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    configure_logging("test-service", "info")  # back to stdout for later tests


def test_one_flat_json_object_per_line(lines: Lines) -> None:
    get_logger().info("order paid", order_id="o-1", total_cents=6993)

    [line] = lines()
    assert list(line) == ["level", "time", "service", "order_id", "total_cents", "msg"]
    assert line["level"] == "info"
    assert ISO_TIME.match(line["time"])
    assert line["service"] == "test-service"
    assert line["msg"] == "order paid"
    assert line["total_cents"] == 6993


@pytest.mark.parametrize(
    ("method", "level"),
    [("debug", "debug"), ("info", "info"), ("warning", "warn"), ("error", "error")],
)
def test_level_names_match_the_other_services(lines: Lines, method: str, level: str) -> None:
    getattr(get_logger(), method)("something happened")

    assert lines()[0]["level"] == level


def test_critical_is_called_fatal(lines: Lines) -> None:
    get_logger().critical("cannot start")

    assert lines()[0]["level"] == "fatal"


def test_lines_below_the_level_are_dropped() -> None:
    stream = io.StringIO()
    configure_logging("test-service", "warn", stream)
    try:
        get_logger().info("not written")
        get_logger().warning("written")
        logging.getLogger("some.library").info("not written either")
    finally:
        configure_logging("test-service", "info")

    assert [json.loads(line)["msg"] for line in stream.getvalue().splitlines()] == ["written"]


def test_bound_fields_reach_every_line_inside_the_block(lines: Lines) -> None:
    log = get_logger()
    with structlog.contextvars.bound_contextvars(request_id="req-1"):
        log.info("first")
        get_logger(order_id="o-1").info("second")
    log.info("after")

    first, second, after = lines()
    assert first["request_id"] == "req-1"
    assert second["request_id"] == "req-1"
    assert second["order_id"] == "o-1"
    assert "request_id" not in after


def test_an_exception_becomes_an_err_field(lines: Lines) -> None:
    log = get_logger()
    try:
        raise ValueError("bad total")
    except ValueError as exc:
        log.error("unexpected error", err=exc)
        log.exception("unexpected error")

    for line in lines():
        assert line["level"] == "error"
        assert line["err"]["type"] == "ValueError"
        assert line["err"]["message"] == "bad total"
        assert "Traceback" in line["err"]["stack"]
        assert "exc_info" not in line


def test_lines_from_the_logging_module_get_the_same_shape(lines: Lines) -> None:
    library = logging.getLogger("uvicorn.error")
    library.warning("worker %s is slow", 3)
    try:
        1 / 0  # noqa: B018 (the test needs a real exception)
    except ZeroDivisionError:
        library.exception("crashed")

    slow, crashed = lines()
    assert list(slow)[:4] == ["level", "time", "service", "logger"]
    assert slow["level"] == "warn"
    assert slow["logger"] == "uvicorn.error"
    assert slow["service"] == "test-service"
    assert slow["msg"] == "worker 3 is slow"
    assert crashed["level"] == "error"
    assert crashed["err"]["type"] == "ZeroDivisionError"


def test_lines_inside_a_span_carry_its_ids(lines: Lines) -> None:
    # The span of a request, as the FastAPI instrumentation makes it.
    ids = trace.SpanContext(
        trace_id=0x4BF92F3577B34DA6A3CE929D0E0E4736, span_id=0x00F067AA0BA902B7, is_remote=False
    )
    with trace.use_span(trace.NonRecordingSpan(ids)):
        get_logger().info("order paid")
        # A library using the logging module. Its own name: a logger made earlier in the
        # test run (sqlalchemy.engine) may have been disabled by MLflow's Alembic setup.
        logging.getLogger("tests.some_library").warning("slow query")
    get_logger().info("orders stopping")

    paid, query, stopping = lines()
    assert list(paid) == ["level", "time", "service", "trace_id", "span_id", "msg"]
    assert paid["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"  # 32 hex digits, as W3C
    assert paid["span_id"] == "00f067aa0ba902b7"  # 16 hex digits, leading zeros kept
    assert (query["trace_id"], query["span_id"]) == (paid["trace_id"], paid["span_id"])
    assert "trace_id" not in stopping
    assert "span_id" not in stopping


def test_a_logger_made_before_configuring_follows_the_configuration() -> None:
    early = get_logger(component="made at import time")  # like `logger = get_logger()`
    stream = io.StringIO()
    configure_logging("test-service", "info", stream)
    try:
        early.info("written later")
    finally:
        configure_logging("test-service", "info")

    line = json.loads(stream.getvalue())
    assert line["service"] == "test-service"
    assert line["component"] == "made at import time"
    assert line["msg"] == "written later"


def test_configuring_again_replaces_the_handler() -> None:
    first, second = io.StringIO(), io.StringIO()
    configure_logging("test-service", "info", first)
    configure_logging("test-service", "info", second)
    try:
        get_logger().info("once")
    finally:
        configure_logging("test-service", "info")

    assert first.getvalue() == ""
    assert len(second.getvalue().splitlines()) == 1
