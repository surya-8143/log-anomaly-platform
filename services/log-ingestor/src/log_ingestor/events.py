"""From what the OpenTelemetry Collector writes to logs.raw to flat log events.

A Kafka message in logs.raw is OTLP JSON (ADR 0024): one batch of one service's log
records, nested as resourceLogs > scopeLogs > logRecords, with every value wrapped in its
type ({"stringValue": "x"}, {"doubleValue": 502.0}, ...). An event is one record, flat,
with plain values, and an ID made from its content.
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

UNKNOWN_SERVICE = "unknown"
Stream = Literal["stdout", "stderr"]
_HEX = re.compile("[0-9a-f]+")
# Postgres refuses these in text: one bad line would stop the ingestor at every restart.
_NOT_STORABLE = re.compile("[\x00\ud800-\udfff]")  # NUL, and half of a UTF-16 pair


@dataclass(frozen=True)
class LogEvent:
    """One log line, as the ingestor stores it and passes it on."""

    event_id: str  # 32 hex characters: the same line always gets the same ID
    time_unix_nano: int  # when the service wrote the line
    service: str
    severity: str | None  # debug, info, warn, error, fatal; None for a line that is not JSON
    message: str  # the shop's fixed text (`msg`), or the whole line if it is not JSON
    attributes: dict[str, Any]  # the line's other fields: status_code, route, err, ...
    trace_id: str | None
    span_id: str | None
    stream: Stream | None  # None if the Collector said neither

    @property
    def time(self) -> datetime:
        """The time to the microsecond (Postgres keeps no more)."""
        seconds, nanos = divmod(self.time_unix_nano, 1_000_000_000)
        return datetime.fromtimestamp(seconds, UTC).replace(microsecond=nanos // 1_000)


@dataclass(frozen=True)
class Decoded:
    """The events of one Kafka message, and how many of its records could not be read."""

    events: list[LogEvent]
    rejected_records: int


class NotOtlpJsonError(ValueError):
    """A Kafka message that is not OTLP JSON log data at all."""


def decode(payload: bytes) -> Decoded:
    """The events in one logs.raw message. A record that cannot be read is counted and
    skipped; a message that is not OTLP JSON raises NotOtlpJsonError."""
    try:
        data = json.loads(payload)
        resource_logs = data["resourceLogs"]
    except (ValueError, TypeError, KeyError) as exc:
        raise NotOtlpJsonError(f"not OTLP JSON log data: {exc}") from exc
    if not isinstance(resource_logs, list):
        raise NotOtlpJsonError("resourceLogs is not a list")

    events: list[LogEvent] = []
    rejected = 0
    for resource_log in resource_logs:
        resource = _attributes(resource_log.get("resource", {}).get("attributes", []))
        service = _text(str(resource.get("service.name") or UNKNOWN_SERVICE))[:64]
        for scope_log in resource_log.get("scopeLogs", []):
            for record in scope_log.get("logRecords", []):
                try:
                    events.append(_event(service, record))
                except (ValueError, TypeError, KeyError, AttributeError):
                    rejected += 1
    return Decoded(events, rejected)


def _event(service: str, record: dict[str, Any]) -> LogEvent:
    time_unix_nano = int(record.get("timeUnixNano") or 0) or int(record["observedTimeUnixNano"])
    attributes = _attributes(record.get("attributes", []))
    iostream = attributes.pop("log.iostream", None)
    body = _value(record.get("body", {}))
    message = body if isinstance(body, str) else "" if body is None else _canonical(body)
    severity = _text(str(record.get("severityText") or "")).lower()[:16] or None
    trace_id = _hex_id(record.get("traceId"), 32)
    span_id = _hex_id(record.get("spanId"), 16)
    stream: Stream | None = iostream if iostream in ("stdout", "stderr") else None
    fields = [
        service,
        time_unix_nano,
        severity,
        message,
        attributes,
        trace_id,
        span_id,
        stream,
    ]
    return LogEvent(
        event_id=hashlib.sha256(_canonical(fields).encode()).hexdigest()[:32],
        time_unix_nano=time_unix_nano,
        service=service,
        severity=severity,
        message=message,
        attributes=attributes,
        trace_id=trace_id,
        span_id=span_id,
        stream=stream,
    )


def _attributes(pairs: list[dict[str, Any]]) -> dict[str, Any]:
    return {_text(str(pair["key"])): _value(pair.get("value", {})) for pair in pairs}


def _value(wrapped: dict[str, Any]) -> Any:
    """An OTLP JSON value without its type wrapper."""
    if "stringValue" in wrapped:
        return _text(str(wrapped["stringValue"]))
    if "boolValue" in wrapped:
        return bool(wrapped["boolValue"])
    if "intValue" in wrapped:
        return int(wrapped["intValue"])  # 64-bit integers travel as text in OTLP JSON
    if "doubleValue" in wrapped:
        return _number(float(wrapped["doubleValue"]))
    if "kvlistValue" in wrapped:  # an object, such as err: {type, message, stack}
        return _attributes(wrapped["kvlistValue"].get("values", []))
    if "arrayValue" in wrapped:
        return [_value(item) for item in wrapped["arrayValue"].get("values", [])]
    if "bytesValue" in wrapped:
        return str(wrapped["bytesValue"])  # base64, as sent
    return None


def _text(value: str) -> str:
    return _NOT_STORABLE.sub("\N{REPLACEMENT CHARACTER}", value)


def _hex_id(value: object, length: int) -> str | None:
    """A trace or span ID as OTLP JSON writes it (lowercase hex), else none."""
    if isinstance(value, str) and len(value) == length and _HEX.fullmatch(value):
        return value
    return None


def _number(value: float) -> int | float | str:
    """The Collector's JSON parser makes every number a float (status_code 502.0). JSON
    has one kind of number, so a whole one goes back to an integer. Postgres cannot store
    NaN or infinity in JSON: those become text."""
    if not math.isfinite(value):
        return str(value)
    if value.is_integer() and abs(value) < 2**53:
        return int(value)
    return value


def _canonical(value: Any) -> str:
    """One JSON text per value: sorted keys, no spaces. The same content, the same text."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
