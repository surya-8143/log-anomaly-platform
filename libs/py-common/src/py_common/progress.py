"""Progress markers on logs.parsed (ADR 0039): how a marker is told from a log line.

log-ingestor sends one to every partition after each batch's lines: its value keeps
``contracts/logs.parsed.progress.schema.json`` (``IngestProgress``), and it carries the
Kafka header ``kind: progress``. A log line has no ``kind`` header, so readers that came
before the markers see every message without one as a line.
"""

from collections.abc import Mapping, Sequence

KIND = "kind"
PROGRESS = b"progress"

#: Header values as confluent-kafka takes and gives them.
Value = str | bytes | None
Headers = list[tuple[str, Value]]

#: The headers of a progress marker, for confluent-kafka's ``produce(headers=...)``.
HEADERS: Headers = [(KIND, PROGRESS)]


def is_progress(headers: Mapping[str, Value] | Sequence[tuple[str, Value]] | None) -> bool:
    """Whether a message with these headers (confluent-kafka's ``Message.headers()``) is a
    progress marker rather than a log line."""
    pairs = headers.items() if isinstance(headers, Mapping) else headers or ()
    return any(key == KIND and value in (PROGRESS, PROGRESS.decode()) for key, value in pairs)
