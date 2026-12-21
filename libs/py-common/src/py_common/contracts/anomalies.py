# Generated from contracts/anomalies.schema.json.
# Do not edit: change the schema, then run `task contracts:generate`.

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class UnseenKey(BaseModel):
    """
    A key training never saw, and how many of the anomaly's lines had it.
    """

    model_config = ConfigDict(
        extra="ignore",
    )
    key: Annotated[str, Field(min_length=1)]
    lines: Annotated[int, Field(ge=1)]


class Anomaly(BaseModel):
    """
    One message on the topic anomalies: something the detector judged unusual, either one service's minute (kind window, the window model, ADR 0033) or one request (kind trace, the trace model, ADR 0034). Written by the detector (ADR 0035, 0036); the Kafka key is the first of services. Delivered at least once: readers drop repeats by anomaly_id. The topic also carries the detector's progress markers (contracts/anomalies.progress.schema.json, ADR 0040), told apart by the Kafka header kind=progress; an anomaly has no kind header. Readers ignore fields they do not know (ADR 0027).
    """

    model_config = ConfigDict(
        extra="ignore",
    )
    anomaly_id: Annotated[str, Field(pattern="^[0-9a-f]{32}$")]
    """
    A hash of what was judged and by which model version: the same verdict always has the same ID.
    """
    kind: Literal["window", "trace"]
    """
    window: one service's minute scored at or above its threshold. trace: one request whose lines are not a known pattern.
    """
    detected_at: AwareDatetime
    """
    When the detector raised it, by the detector's clock (UTC). The lines' own times are start and end.
    """
    start: AwareDatetime
    """
    window: the minute's start. trace: the time of its first line.
    """
    end: AwareDatetime
    """
    window: the minute's end, not included (start + 60 s). trace: the time of its last line.
    """
    services: Annotated[list[str], Field(min_length=1)]
    """
    window: its one service. trace: the services the request went through, each once, in the order they first wrote.
    """
    trace_id: Annotated[str | None, Field(pattern="^[0-9a-f]{32}$")]
    """
    trace: the request's W3C trace ID (ADR 0017). window: null.
    """
    score: float | None
    """
    window: the model's score for the minute. trace: null (a pattern is known or not).
    """
    threshold: float | None
    """
    window: its service's threshold; the minute alerts when score >= threshold. trace: null.
    """
    lines: Annotated[int, Field(ge=0)]
    """
    window: the service's lines in the minute (0 when it wrote nothing). trace: the request's lines.
    """
    errors: Annotated[int, Field(ge=0)]
    """
    How many of those lines have the level error or fatal.
    """
    keys: Annotated[list[str] | None, Field(max_length=100)]
    """
    trace: its lines' keys (ADR 0032) in time order, the first 100 if it has more. window: null.
    """
    unseen: Annotated[list[UnseenKey], Field(max_length=3)]
    """
    Its keys that training never saw (window: that service never wrote them in a normal minute; trace: no normal request wrote them), the most common first, at most 3.
    """
    model: Literal["shop_windows", "shop_traces"]
    """
    The registered model that judged it: shop_windows (kind window) or shop_traces (kind trace).
    """
    model_version: Annotated[int | None, Field(ge=1)]
    """
    That model's version in the MLflow registry, or null when the detector loaded it from a folder.
    """
