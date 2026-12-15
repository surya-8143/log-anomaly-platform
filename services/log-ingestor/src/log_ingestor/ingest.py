"""One batch, from logs.raw messages to stored and parsed events. Kafka is not here: the
caller reads the messages, then publishes the parsed events and marks the batch as read
(runner.py), so this part can be tested with a real database and no broker."""

import json
import time
from dataclasses import dataclass
from typing import Protocol

from log_ingestor import metrics
from log_ingestor.events import LogEvent, NotOtlpJsonError, decode
from log_ingestor.templates import Templates
from py_common.logs import get_logger

logger = get_logger()


@dataclass(frozen=True)
class ParsedEvent:
    """An event with its template: what goes to logs.parsed (task 4.4 makes it a contract)."""

    event: LogEvent
    template_id: int
    template: str

    @property
    def key(self) -> bytes:
        """The Kafka key: one service's events go to one partition, in order."""
        return self.event.service.encode()

    def to_json(self) -> bytes:
        event = self.event
        return json.dumps(
            {
                "event_id": event.event_id,
                "time": event.time.isoformat().replace("+00:00", "Z"),
                "time_unix_nano": event.time_unix_nano,
                "service": event.service,
                "severity": event.severity,
                "message": event.message,
                "template_id": self.template_id,
                "template": self.template,
                "attributes": event.attributes,
                "trace_id": event.trace_id,
                "span_id": event.span_id,
                "stream": event.stream,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()


class Storage(Protocol):
    def save_batch(
        self, events: list[tuple[LogEvent, int]], templates: dict[int, str], state: bytes | None
    ) -> int: ...


@dataclass(frozen=True)
class BatchResult:
    parsed: list[ParsedEvent]
    stored: int  # events new to the database
    new_templates: list[int]


class Ingestor:
    """Turns a batch of logs.raw messages into stored, parsed events."""

    def __init__(self, store: Storage, templates: Templates) -> None:
        self._store = store
        self._templates = templates

    def process(self, payloads: list[bytes]) -> BatchResult:
        events = self._decode(payloads)
        with_ids: list[tuple[LogEvent, int]] = []
        for event in events:
            started = time.perf_counter()
            template_id = self._templates.parse(event.message)
            metrics.PARSE_SECONDS.observe(time.perf_counter() - started)
            with_ids.append((event, template_id))

        texts = self._templates.texts()
        used = {template_id: texts[template_id] for _, template_id in with_ids}
        new_templates = self._templates.new_ids()
        # One transaction: if it fails, nothing of this batch is stored, the process
        # stops, and the batch (not marked as read) is read again from the last state.
        stored = self._store.save_batch(with_ids, used, self._templates.take_state())

        for template_id in new_templates:
            logger.info("template created", template_id=template_id, template=texts[template_id])
        metrics.TEMPLATES_CREATED.inc(len(new_templates))
        metrics.STORED.inc(stored)
        for event in events:
            metrics.RECORDS.labels(service=event.service).inc()
        parsed = [ParsedEvent(event, tid, texts[tid]) for event, tid in with_ids]
        return BatchResult(parsed=parsed, stored=stored, new_templates=new_templates)

    def _decode(self, payloads: list[bytes]) -> list[LogEvent]:
        events: list[LogEvent] = []
        for payload in payloads:
            try:
                decoded = decode(payload)
            except NotOtlpJsonError as exc:
                # Kept out rather than stopping the pipeline: a bad message would otherwise
                # be read again forever.
                logger.warning("message skipped", reason="not_otlp_json", err=exc)
                metrics.REJECTED_MESSAGES.inc()
                continue
            if decoded.rejected_records:
                logger.warning(
                    "records skipped", reason="unreadable", count=decoded.rejected_records
                )
                metrics.REJECTED_RECORDS.inc(decoded.rejected_records)
            events.extend(decoded.events)
        return events
