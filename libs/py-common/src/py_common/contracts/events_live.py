# Generated from contracts/events.live.schema.json.
# Do not edit: change the schema, then run `task contracts:generate`.

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class IncidentState(BaseModel):
    """
    The incident as it is when the message is sent: after later events, if they were sent together. The same fields as the API's incidents.
    """

    model_config = ConfigDict(
        extra="ignore",
    )
    incident_id: Annotated[str, Field(pattern="^[0-9a-f]{32}$")]
    """
    Its first anomaly's ID.
    """
    status: Literal["open", "resolved"]
    """
    open, or resolved (then resolved_at is set).
    """
    severity: Literal["minor", "major", "critical"]
    started_at: AwareDatetime
    """
    Its anomalies' earliest start, in the lines' own time.
    """
    last_end_at: AwareDatetime
    """
    Its anomalies' latest end, in the lines' own time.
    """
    detected_at: AwareDatetime
    """
    When the detector raised its first anomaly, by the detector's clock.
    """
    opened_at: AwareDatetime
    """
    When it opened, by the correlator's clock.
    """
    resolved_at: AwareDatetime | None
    """
    When it resolved, by the correlator's clock; null while open.
    """
    services: Annotated[list[str], Field(min_length=1)]
    """
    The services its anomalies were about, in the order they first alerted.
    """
    silent_services: list[str]
    """
    Services with a minute of no lines that the model found unusual.
    """
    error_services: list[str]
    """
    Services with an unusual minute that had error lines.
    """
    windows: Annotated[int, Field(ge=0)]
    """
    Its anomalous service-minutes.
    """
    traces: Annotated[int, Field(ge=0)]
    """
    Its anomalous requests.
    """


class IncidentEvent(BaseModel):
    """
    One message on the topic events.live: something that happened to an incident (opened, escalated, resolved), with the incident as it is when the message is sent. Written by the correlator (ADR 0041, 0055) once it has stored the event, in the order the events happened; the Kafka key is incident_id. Read by the API, which sends it on to the dashboards over its WebSocket. Delivered at least once: readers drop repeats by event_id. Later kinds of message on this topic will have their own schema and a Kafka header kind, as progress markers do (ADR 0040); an incident event has no kind header. Readers ignore fields they do not know (ADR 0027).
    """

    model_config = ConfigDict(
        extra="ignore",
    )
    event_id: Annotated[int, Field(ge=1, le=9007199254740991)]
    """
    The event's number in the correlator's store: later events have higher numbers. At most 2^53 - 1, so a JavaScript number holds it exactly.
    """
    kind: Literal["opened", "escalated", "resolved"]
    """
    opened: its first anomaly. escalated: its severity rose. resolved: the detector judged 3 minutes past its latest anomaly and found nothing new.
    """
    severity: Literal["minor", "major", "critical"]
    """
    The incident's severity when the event happened (it only rises).
    """
    at: AwareDatetime
    """
    When the event happened, by the correlator's clock (UTC).
    """
    incident: IncidentState
