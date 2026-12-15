"""The shared JSON log line (ADR 0014), for every Python service.

One JSON object per line, on stdout::

    {"level":"info","time":"2026-12-15T09:00:00.000Z","service":"shop-orders",
     "request_id":"…","trace_id":"4bf9…","span_id":"00f0…","order_id":"…","msg":"order paid"}

- ``msg`` is fixed text, so the log parser (Drain3) sees one template per kind of event.
  Values go in their own fields: ``log.info("order paid", order_id=order_id)``.
- ``level`` is a lowercase name: debug, info, warn, error, fatal.
- Lines from libraries that use the standard ``logging`` module (uvicorn, SQLAlchemy,
  Alembic) get the same shape, with a ``logger`` field that names the library.
- An exception goes in an ``err`` field: ``{"type", "message", "stack"}``. Pass it as
  ``err=exc``, or call ``log.exception(...)`` inside an ``except`` block.
- A line written inside an OpenTelemetry span (while handling a request) carries the
  span's ``trace_id`` and ``span_id`` (ADR 0017); a line outside any span has neither.

Fields bound with ``structlog.contextvars.bound_contextvars(request_id=...)`` appear on
every line written inside that block, also from other functions.
"""

from __future__ import annotations

import logging
import sys
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal, TextIO, get_args

import structlog
from opentelemetry import trace
from structlog.typing import EventDict, Processor, WrappedLogger

LogLevel = Literal["debug", "info", "warn", "error", "fatal"]
LOG_LEVELS: tuple[LogLevel, ...] = get_args(LogLevel)

_STDLIB_LEVEL: dict[LogLevel, int] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warn": logging.WARNING,
    "error": logging.ERROR,
    "fatal": logging.CRITICAL,
}
# Python names some levels differently from ADR 0014.
_LEVEL_NAME = {"warning": "warn", "critical": "fatal", "exception": "error"}
# These come first in every line, in this order; then the event's own fields; `msg` last.
_FIRST = ("level", "time", "service", "logger", "request_id", "trace_id", "span_id")
# Marks the handler this module installs, so configuring again replaces only it.
_HANDLER_NAME = "py_common.logs"


def configure_logging(service: str, level: LogLevel = "info", stream: TextIO | None = None) -> None:
    """Write every log line of this process to `stream` (stdout by default), in the
    shared format. Calling it again replaces the earlier setup (tests do this)."""
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,  # fields bound per request
        _add_trace,
        structlog.stdlib.add_log_level,
        _rename_level,
        _add_time,
        _add_service(service),
        _error_field,
    ]
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,  # drop lines below `level` before any work
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        # Not cached, so that configuring again (tests) reaches loggers already in use.
        cache_logger_on_first_use=False,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        # Lines from the logging module have not been through `shared` yet.
        foreign_pre_chain=[structlog.stdlib.add_logger_name, *shared],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            _order_fields,
            structlog.processors.JSONRenderer(default=str, separators=(",", ":")),
        ],
    )
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.set_name(_HANDLER_NAME)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    for old in [h for h in root.handlers if h.get_name() == _HANDLER_NAME]:
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(_STDLIB_LEVEL[level])
    logging.captureWarnings(True)  # Python warnings become log lines too


def get_logger(**fields: Any) -> structlog.stdlib.BoundLogger:
    """A logger; `fields` are added to every line it writes.

    Safe at import time: the logger takes the configuration in force when it writes,
    so a module-level ``logger = get_logger()`` follows a later `configure_logging`.
    """
    logger: structlog.stdlib.BoundLogger = structlog.stdlib.get_logger(**fields)
    return logger


def _add_trace(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    """The IDs of the span in progress, so the detector can group one request's lines
    across services. Lines outside any span (start, stop) get none."""
    ids = trace.get_current_span().get_span_context()
    if ids.is_valid:
        event_dict.setdefault("trace_id", trace.format_trace_id(ids.trace_id))
        event_dict.setdefault("span_id", trace.format_span_id(ids.span_id))
    return event_dict


def _rename_level(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    level = event_dict.get("level", "info")
    event_dict["level"] = _LEVEL_NAME.get(level, level)
    return event_dict


def _add_time(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    # ISO 8601 in UTC with milliseconds, like the Node and Go services.
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    event_dict["time"] = now.replace("+00:00", "Z")
    return event_dict


def _add_service(service: str) -> Callable[[WrappedLogger, str, EventDict], EventDict]:
    def add_service(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
        event_dict["service"] = service
        return event_dict

    return add_service


def _error_field(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    """An exception, from `err=exc` or `exc_info`, becomes `err: {type, message, stack}`."""
    exc_info = event_dict.pop("exc_info", None)
    error = event_dict.get("err")
    if not isinstance(error, BaseException):
        error = _exception_from(exc_info)
    if error is not None:
        event_dict["err"] = {
            "type": type(error).__name__,
            "message": str(error),
            "stack": "".join(traceback.format_exception(error)),
        }
    return event_dict


def _exception_from(exc_info: object) -> BaseException | None:
    if isinstance(exc_info, BaseException):
        return exc_info
    if isinstance(exc_info, tuple):
        value = exc_info[1] if len(exc_info) == 3 else None
        return value if isinstance(value, BaseException) else None
    if exc_info:  # True: the exception being handled right now
        return sys.exc_info()[1]
    return None


def _order_fields(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    msg = event_dict.pop("event", "")
    ordered: EventDict = {key: event_dict.pop(key) for key in _FIRST if key in event_dict}
    ordered.update(event_dict)
    ordered["msg"] = msg
    return ordered


__all__ = ["LOG_LEVELS", "LogLevel", "configure_logging", "get_logger"]
