# Generated from contracts/logs.parsed.progress.schema.json.
# Do not edit: change the schema, then run `task contracts:generate`.

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict


class IngestProgress(BaseModel):
    """
    A progress marker on the topic logs.parsed (ADR 0039), not a log line: log-ingestor has sent every line it has read so far, and the latest of them was written at `latest`. After each batch it sends one to every partition, after that batch's lines, with the Kafka header kind=progress (a log line has no kind header). Kafka keeps the order within a partition, so a reader that reaches a marker has read every line of that partition sent before it. Readers ignore fields they do not know (ADR 0027).
    """

    model_config = ConfigDict(
        extra="ignore",
    )
    latest: AwareDatetime
    """
    When the latest line log-ingestor has read was written. UTC (Z), to the microsecond, as a line's time. Lines read later can still be a little older, as lines can be out of order before log-ingestor (readers allow some lateness).
    """
