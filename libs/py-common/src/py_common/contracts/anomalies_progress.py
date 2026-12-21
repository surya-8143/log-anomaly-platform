# Generated from contracts/anomalies.progress.schema.json.
# Do not edit: change the schema, then run `task contracts:generate`.

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict


class DetectorProgress(BaseModel):
    """
    A progress marker on the topic anomalies (ADR 0040), not an anomaly: the detector has judged every window and every trace that ended at or before `judged_until`, and sent every anomaly it found among them before this marker. It sends one after a batch whose judged time crossed into a new minute, with the Kafka header kind=progress (an anomaly has no kind header). The topic has one partition, so a reader that reaches a marker has read every anomaly about lines up to `judged_until`: a time with no anomaly up to it was judged normal, or not judged at all (a minute with no line, or a warm-up). Readers ignore fields they do not know (ADR 0027).
    """

    model_config = ConfigDict(
        extra="ignore",
    )
    judged_until: AwareDatetime
    """
    Every window ending at or before it is scored, and every trace whose last line is at or before it is judged. UTC (Z), in the lines' own time, as an anomaly's start and end. It never goes back while the detector runs; after a restart it can be a little behind the last one sent before (readers keep the latest).
    """
