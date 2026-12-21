"""One log line as the detector sees it, and its key (ADR 0035).

A line's **key** names what it says happened: its service, level and template, and for a
request also its method, route and status code. The models were trained on keys built
by ``logad export`` (``ml/src/logad/shop.py``, ADR 0032), so this module builds them the
same way, character for character:

- ``service | level | template``, with ``-`` for a line with no level;
- plus `` | method route status`` when the line has a route, with ``-`` for a missing
  method or status code.

The export reads `method`, `route`, `status_code` and `duration_ms` out of the line's
attributes in SQL, and a value of the wrong JSON type reads as null there. The same
rules apply here: a text status code is no status code, ``true`` is not a number, and a
status code with a fraction is rounded half away from zero, as Postgres rounds.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from py_common.contracts import ParsedLogEvent

#: The levels that count as errors (the export's ``ERROR_LEVELS``).
ERROR_LEVELS = frozenset({"error", "fatal"})
WARNING_LEVEL = "warn"


@dataclass(frozen=True, slots=True)
class Line:
    """The parts of a logs.parsed message the models use."""

    event_id: str
    time: datetime  # aware, UTC
    service: str
    severity: str | None
    template: str
    method: str | None = None
    route: str | None = None
    status_code: int | None = None
    duration_ms: float | None = None
    trace_id: str | None = None

    @property
    def key(self) -> str:
        line = f"{self.service} | {self.severity or '-'} | {self.template}"
        if self.route is None:
            return line
        status = "-" if self.status_code is None else str(self.status_code)
        return f"{line} | {self.method or '-'} {self.route} {status}"

    @property
    def is_error(self) -> bool:
        return self.severity in ERROR_LEVELS

    @property
    def is_warning(self) -> bool:
        return self.severity == WARNING_LEVEL

    @property
    def is_request(self) -> bool:
        return self.route is not None

    @property
    def is_server_error(self) -> bool:
        return self.is_request and self.status_code is not None and self.status_code >= 500


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _number(value: Any) -> float | None:
    """A JSON number, or None (JSON ``true`` is not one, though Python's bool is an int)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _status(value: Any) -> int | None:
    number = _number(value)
    if number is None:
        return None
    if isinstance(value, int):
        return value
    return int(Decimal(repr(number)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def line_from(
    *,
    event_id: str,
    time: datetime,
    service: str,
    severity: str | None,
    template: str,
    attributes: Mapping[str, Any],
    trace_id: str | None,
) -> Line:
    """A line from a message's fields, reading the attributes as the export's SQL does."""
    if time.tzinfo is None:
        raise ValueError("a line's time must carry its time zone")
    return Line(
        event_id=event_id,
        time=time.astimezone(UTC),
        service=service,
        severity=severity,
        template=template,
        method=_text(attributes.get("method")),
        route=_text(attributes.get("route")),
        status_code=_status(attributes.get("status_code")),
        duration_ms=_number(attributes.get("duration_ms")),
        trace_id=trace_id,
    )


def from_event(event: ParsedLogEvent) -> Line:
    """A line from a logs.parsed message (``py_common.contracts``)."""
    return line_from(
        event_id=event.event_id,
        time=event.time,
        service=event.service,
        severity=event.severity,
        template=event.template,
        attributes=event.attributes,
        trace_id=event.trace_id,
    )
