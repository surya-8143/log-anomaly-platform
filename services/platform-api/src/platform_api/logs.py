"""Log lines as the API shows them: in an incident's detail now, and in log search
(GET /logs) with task 6.3 (c)."""

from typing import Any

from pydantic import BaseModel, Field

from platform_api.reading import Utc
from platform_api.sources import log_events

# What a LogLine is made of, for a query's select().
COLUMNS = (
    log_events.c.time,
    log_events.c.event_id,
    log_events.c.service,
    log_events.c.severity,
    log_events.c.template_id,
    log_events.c.message,
    log_events.c.attributes,
    log_events.c.trace_id,
    log_events.c.span_id,
)
# In time order; two lines of one microsecond, by ID.
IN_ORDER = (log_events.c.time, log_events.c.event_id)


class LogLine(BaseModel):
    time: Utc = Field(description="When the service wrote it")
    event_id: str
    service: str
    severity: str | None = Field(description="debug, info, warn, error or fatal; null: not JSON")
    template_id: int
    message: str
    attributes: dict[str, Any] = Field(description="Its other fields: route, status_code, ...")
    trace_id: str | None
    span_id: str | None
