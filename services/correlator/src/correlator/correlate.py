"""The correlator's core (ADR 0041): anomalies in, incidents out.

It has no Kafka, no database and no clock of its own: the runner gives it the anomalies
and the detector's progress markers in the topic's order, and takes the changes after
each batch to store them.

- **One incident at a time, across services.** The first anomaly opens it, and every
  anomaly that comes while it is open joins it, whatever its service: a fault in one
  service shows up in the services that call it, and one incident tells that story
  better than three. Its ID is the first anomaly's, so reading the topic again gives the
  same incidents.
- **It resolves in the lines' own time,** once the detector has judged `resolve_after`
  (3 minutes) past the end of its latest anomaly and found nothing new. The detector's
  progress markers say how far it has judged (ADR 0040). A detector that is behind or
  stopped sends no marker past what it has not judged, so an incident never resolves
  while its anomalies are still to come.
- **Severity only rises:**
  - critical: a service went silent (the model judged a minute with no line of it
    unusual), or minutes of two services alerted with error lines;
  - major: an anomaly with error lines;
  - minor: anything else (unusual requests or volumes, no errors).
- **Events** (opened, escalated, resolved) are what the notifier sends on.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from py_common.contracts import Anomaly

Severity = Literal["minor", "major", "critical"]
#: Each worse than the one before.
SEVERITIES: tuple[Severity, ...] = ("minor", "major", "critical")
EventKind = Literal["opened", "escalated", "resolved"]
EVENT_KINDS: tuple[EventKind, ...] = ("opened", "escalated", "resolved")

#: How long the detector must judge past an incident's latest anomaly, finding nothing
#: new, before it resolves: the plan's "3 normal windows".
RESOLVE_AFTER = timedelta(minutes=3)
#: The trace IDs an incident keeps as examples: its first anomalous requests.
SAMPLE_TRACES = 5

Clock = Callable[[], datetime]


def wall_clock() -> datetime:
    return datetime.now(UTC)


@dataclass
class Incident:
    """One incident, as it is now. Times named `opened_at`, `resolved_at` and
    `detected_at` are wall-clock times; `started` and `last_end` are the lines' own."""

    incident_id: str  # its first anomaly's ID
    severity: Severity
    started: datetime  # the earliest start of its anomalies
    last_end: datetime  # the latest end of its anomalies
    detected_at: datetime  # when the detector raised its first anomaly (the detector's clock)
    opened_at: datetime  # when it opened (the correlator's clock)
    resolved_at: datetime | None = None  # null while open
    services: list[str] = field(default_factory=list)  # in the order they first alerted
    silent_services: list[str] = field(default_factory=list)  # a minute with no line alerted
    error_services: list[str] = field(default_factory=list)  # a minute with error lines alerted
    windows: int = 0  # its anomalous service-minutes
    traces: int = 0  # its anomalous requests
    # Keys training never saw, and how many lines of its anomalies had them. A line can
    # count twice, in its minute and in its request: this ranks keys, it counts nothing.
    unseen: Counter[str] = field(default_factory=Counter)
    sample_traces: list[str] = field(default_factory=list)

    @property
    def is_open(self) -> bool:
        return self.resolved_at is None

    @property
    def status(self) -> Literal["open", "resolved"]:
        return "open" if self.is_open else "resolved"

    def top_unseen(self, limit: int | None = None) -> list[tuple[str, int]]:
        """The unseen keys, the most lines first, then by key (the same order every time)."""
        ranked = sorted(self.unseen.items(), key=lambda pair: (-pair[1], pair[0]))
        return ranked if limit is None else ranked[:limit]

    def join(self, anomaly: Anomaly) -> None:
        """Takes an anomaly in; its severity can only rise."""
        self.started = min(self.started, anomaly.start)
        self.last_end = max(self.last_end, anomaly.end)
        _extend(self.services, anomaly.services)
        if anomaly.kind == "window":
            self.windows += 1
            service = anomaly.services[0]
            if anomaly.lines == 0:
                _extend(self.silent_services, [service])
            if anomaly.errors > 0:
                _extend(self.error_services, [service])
        else:
            self.traces += 1
            if anomaly.trace_id is not None and len(self.sample_traces) < SAMPLE_TRACES:
                _extend(self.sample_traces, [anomaly.trace_id])
        for unseen in anomaly.unseen:
            self.unseen[unseen.key] += unseen.lines
        level: Severity = "major" if anomaly.errors > 0 else "minor"
        if self.silent_services or len(self.error_services) >= 2:
            level = "critical"
        self.severity = max(self.severity, level, key=SEVERITIES.index)


def _extend(items: list[str], more: list[str]) -> None:
    items.extend(item for item in dict.fromkeys(more) if item not in items)


@dataclass(frozen=True)
class Event:
    """Something the notifier tells people about."""

    incident_id: str
    kind: EventKind
    severity: Severity  # the incident's, when it happened
    at: datetime  # the correlator's clock


@dataclass(frozen=True)
class Link:
    """An anomaly, and the incident it opened or joined."""

    incident_id: str
    anomaly: Anomaly
    joined_at: datetime  # the correlator's clock


@dataclass
class Changes:
    """What changed since the last `take()`: to be stored together."""

    incidents: dict[str, Incident] = field(default_factory=dict)  # each as it is now
    links: list[Link] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.incidents or self.links or self.events)


class Correlator:
    """Groups anomalies into incidents, one open at a time; resolves the open one by the
    detector's progress markers. Give it the open incident a previous run left."""

    def __init__(
        self,
        open_incident: Incident | None = None,
        *,
        resolve_after: timedelta = RESOLVE_AFTER,
        clock: Clock = wall_clock,
    ) -> None:
        if open_incident is not None and not open_incident.is_open:
            raise ValueError(f"incident {open_incident.incident_id} is resolved already")
        self.open = open_incident
        #: How far the detector has judged, by its latest marker; None: no marker yet.
        self.judged_until: datetime | None = None
        self.resolve_after = resolve_after
        self._clock = clock
        self._changes = Changes()

    def add(self, anomaly: Anomaly) -> None:
        """An anomaly opens an incident, or joins the open one. Give each anomaly once."""
        now = self._clock()
        incident = self.open
        if incident is None:
            incident = self.open = Incident(
                incident_id=anomaly.anomaly_id,
                severity=SEVERITIES[0],
                started=anomaly.start,
                last_end=anomaly.end,
                detected_at=anomaly.detected_at,
                opened_at=now,
            )
            incident.join(anomaly)
            self._event(incident, "opened", now)
        else:
            before = incident.severity
            incident.join(anomaly)
            if incident.severity != before:
                self._event(incident, "escalated", now)
        self._changes.incidents[incident.incident_id] = incident
        self._changes.links.append(Link(incident.incident_id, anomaly, now))

    def progress(self, judged_until: datetime) -> None:
        """A progress marker: the detector has judged every line up to `judged_until`.
        A marker behind the latest one (after the detector restarted) changes nothing."""
        if self.judged_until is None or judged_until > self.judged_until:
            self.judged_until = judged_until
        incident = self.open
        if incident is not None and self.judged_until >= incident.last_end + self.resolve_after:
            now = self._clock()
            incident.resolved_at = now
            self.open = None
            self._event(incident, "resolved", now)
            self._changes.incidents[incident.incident_id] = incident

    def take(self) -> Changes:
        """The changes since the last call, which then start again from nothing."""
        changes, self._changes = self._changes, Changes()
        return changes

    def _event(self, incident: Incident, kind: EventKind, at: datetime) -> None:
        self._changes.events.append(Event(incident.incident_id, kind, incident.severity, at))
