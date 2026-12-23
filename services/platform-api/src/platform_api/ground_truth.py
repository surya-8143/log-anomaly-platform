"""Chaos's ground truth in SQL (ADR 0043): when a stretch of the lines' time meets a fault.

A fault's span runs from its injection to FAULT_MARGIN after it was healed, and stays open
while it is in place: a restart or a backlog outlasts the fault. An incident's detail names
the faults its anomalies meet (ADR 0066); the drift chart leaves out the minutes that meet
one (ADR 0067); a fault's detection names the incidents that took a sign of it (ADR 0068).

logad chaos-eval has the same rule (DEFAULT_MARGIN_S, Signal.meets): a change here changes it
there too.
"""

from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, and_, false, or_, true

from platform_api.sources import faults, incident_anomalies

FAULT_MARGIN = timedelta(seconds=120)


def meets_fault(
    start_at: ColumnElement[datetime],
    end_at: ColumnElement[datetime],
    *,
    window: bool | ColumnElement[bool],
) -> ColumnElement[bool]:
    """Whether [start_at, end_at] meets a fault's span. A window's end is excluded, so the
    minute that ends as the fault starts is not a sign of it; a trace's last line is
    included. `window` is a SQL condition when the rows are of both kinds. A fault never
    injected has no start: SQL's comparisons with null are never true, so it meets nothing."""
    is_window = true() if window is True else false() if window is False else window
    since = faults.c.started_at
    reaches = or_(and_(is_window, end_at > since), and_(~is_window, end_at >= since))
    before_end = or_(faults.c.ended_at.is_(None), start_at <= faults.c.ended_at + FAULT_MARGIN)
    return and_(reaches, before_end)


def anomaly_meets_fault() -> ColumnElement[bool]:
    """Whether an anomaly an incident took (incidents.incident_anomalies) meets a fault's span."""
    took = incident_anomalies
    return meets_fault(took.c.start_at, took.c.end_at, window=took.c.kind == "window")


def fault_until() -> ColumnElement[datetime]:
    """Where a fault's span ends: FAULT_MARGIN after it was healed; null while in place."""
    return faults.c.ended_at + FAULT_MARGIN
