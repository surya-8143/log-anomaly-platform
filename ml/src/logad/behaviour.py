"""Real minutes of a chaos campaign, recorded for the detector's model-behaviour tests
(task 5.7, ADR 0044).

A **case** is one minute of the shop: every line written in it, and every line of each
trace with a line in it, so that no request is cut in two. With it go the verdicts the
live detector gave: which services' windows alerted in that minute, and which of those
traces alerted. The detector's tests replay the lines through its core, with a copy of
the deployed models, and require those verdicts.

The cases are chosen by rule, not by hand:

- **normal:** the quietest and the busiest minute (by lines) that meet no fault's span
  and in which nothing alerted;
- **a known false alarm:** the normal minute in which a window alerted most (its score
  furthest over its threshold), if one did. The right verdict there is "nothing", which
  the deployed models get wrong; the tests expect them to, so a model that gets it right
  is noticed;
- **one per scenario:** its first fault in which a window alerted, and of that fault's
  span, the minute in which a window alerted most.

Each case is a file, ``<name>.json``, one line of the shop per line of the file.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from logad.chaos_eval import (
    CAMPAIGN_SQL,
    DEFAULT_MARGIN_S,
    FAULTS_SQL,
    LATEST_SQL,
    Campaign,
    EvaluationError,
    Fault,
)
from logad.files import write_text
from logad.shop import UnreachableError, conninfo, where

log = logging.getLogger(__name__)

MINUTE = timedelta(minutes=1)
#: A trace with a line in the case's minute is read whole, within this much either side.
TRACE_REACH = MINUTE
#: The only attributes the detector reads (lines.line_from); the rest are left out.
ATTRIBUTES = ("method", "route", "status_code", "duration_ms")
COLUMNS = ["time", "service", "severity", "template", "attributes", "trace_id"]
NEEDED = {
    "chaos.faults": "chaos-controller",
    "detector.window_scores": "the detector",
    "detector.anomalies": "the detector",
    "public.log_events": "log-ingestor",
}


@dataclass(frozen=True)
class Scored:
    """One row of detector.window_scores: a service's minute and its verdict."""

    start: datetime
    service: str
    score: float
    threshold: float
    alert: bool
    lines: int
    model_version: int | None

    @property
    def over(self) -> float:
        """How far over (or under, below 1) its threshold the score is."""
        return self.score / self.threshold if self.threshold else float("inf")


@dataclass(frozen=True)
class Choice:
    name: str
    minute: datetime
    why: str
    fault: Fault | None = None
    known_wrong: bool = False


def _meets(start: datetime, spans: Iterable[tuple[datetime, datetime]]) -> bool:
    """Whether the minute from `start` meets a span (ADR 0043's rule for normal minutes)."""
    return any(start <= until and start + MINUTE > since for since, until in spans)


def choose(
    campaign: Campaign, faults: Sequence[Fault], scores: Sequence[Scored], margin_s: int
) -> list[Choice]:
    """The cases, by the module's rules, from the campaign's faults and scored minutes."""
    margin = timedelta(seconds=margin_s)
    injected = [f for f in faults if f.started_at is not None]
    span_of = {
        f.id: (f.started_at, (f.ended_at or campaign.ended_at) + margin)
        for f in injected
        if f.started_at is not None
    }
    minutes: dict[datetime, list[Scored]] = {}
    for row in scores:
        if campaign.started_at <= row.start + MINUTE and row.start < campaign.ended_at:
            minutes.setdefault(row.start, []).append(row)

    chosen: list[Choice] = []
    normal = {m: rows for m, rows in minutes.items() if not _meets(m, span_of.values())}
    quiet = sorted(
        (m for m, rows in normal.items() if not any(r.alert for r in rows)),
        key=lambda m: (sum(r.lines for r in normal[m]), m),
    )
    if quiet:
        chosen.append(Choice("normal-quiet", quiet[0], "the quietest normal minute"))
    if len(quiet) > 1:
        chosen.append(Choice("normal-busy", quiet[-1], "the busiest normal minute"))
    alerting = [(r.over, m) for m, rows in normal.items() for r in rows if r.alert]
    if alerting:
        worst = min(alerting, key=lambda pair: (-pair[0], pair[1]))[1]
        chosen.append(
            Choice(
                "false-alarm",
                worst,
                "the normal minute whose window alerted most: nothing should alert",
                known_wrong=True,
            )
        )
    for scenario in sorted({f.scenario for f in injected}):
        for fault in sorted((f for f in injected if f.scenario == scenario), key=lambda f: f.id):
            since, until = span_of[fault.id]
            hits = [
                (r.over, m)
                for m, rows in minutes.items()
                if _meets(m, [(since, until)])
                for r in rows
                if r.alert
            ]
            if hits:
                strongest = min(hits, key=lambda pair: (-pair[0], pair[1]))[1]
                why = f"fault {fault.id}'s minute whose window alerted most"
                chosen.append(Choice(scenario, strongest, why, fault))
                break
    return chosen


# ---------------------------------------------------------------- platform-db

SCORES_SQL = """
SELECT start_at, service, score, threshold, alert, lines, model_version
FROM detector.window_scores
WHERE start_at >= %(since)s AND start_at < %(ended)s
ORDER BY start_at, service
"""

LINES_SQL = """
WITH traced AS (
    SELECT DISTINCT trace_id FROM log_events
    WHERE time >= %(since)s AND time < %(until)s AND trace_id IS NOT NULL
)
SELECT e.time, e.service, e.severity, t.template, e.attributes, e.trace_id
FROM log_events e JOIN log_templates t USING (template_id)
WHERE (e.time >= %(since)s AND e.time < %(until)s)
   OR (e.time >= %(reach_since)s AND e.time < %(reach_until)s
       AND e.trace_id IN (SELECT trace_id FROM traced))
ORDER BY e.time, e.service, e.event_id
"""

ALERTED_SQL = """
SELECT DISTINCT trace_id, model_version FROM detector.anomalies
WHERE kind = 'trace' AND trace_id = ANY(%(ids)s)
ORDER BY trace_id
"""


def _row(
    time: datetime,
    service: str,
    severity: str | None,
    template: str,
    attributes: Mapping[str, Any] | None,
    trace_id: str | None,
) -> list[Any]:
    kept = {k: attributes[k] for k in ATTRIBUTES if attributes and k in attributes}
    return [time.isoformat(), service, severity, template, kept, trace_id]


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def case_json(case: Mapping[str, Any]) -> str:
    """The case as JSON: its fields one per line, then one line of the shop per line."""
    head = json.dumps({k: v for k, v in case.items() if k != "lines"}, indent=2)
    rows = ",\n".join(
        "    " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in case["lines"]
    )
    return head[: -len("\n}")] + ',\n  "lines": [\n' + rows + "\n  ]\n}\n"


def record_campaign(
    database_url: str,
    out_dir: Path,
    *,
    campaign: int | None = None,
    margin_s: int = DEFAULT_MARGIN_S,
) -> list[Path]:
    """Writes one file per case of a campaign (by default the latest that ended) into
    `out_dir/campaign-<id>/`; returns their paths. Needs the `platform` extra."""
    import psycopg  # only the commands that read platform-db need it

    try:
        connected = psycopg.connect(conninfo(database_url), connect_timeout=10)
    except psycopg.OperationalError as error:
        raise UnreachableError(
            f"platform-db at {where(database_url)} is not answering; start it with"
            f" `task up PROFILES=pipeline` ({str(error).strip()})"
        ) from error
    written: list[Path] = []
    with connected as connection:
        connection.execute("SET TIME ZONE 'UTC'")
        for table, writer in NEEDED.items():
            found = connection.execute("SELECT to_regclass(%s) IS NOT NULL", (table,)).fetchone()
            if not (found and found[0]):
                raise EvaluationError(f"platform-db has no {table}: it is written by {writer}")
        row = (
            connection.execute(LATEST_SQL)
            if campaign is None
            else connection.execute(CAMPAIGN_SQL, (campaign,))
        ).fetchone()
        if row is None:
            raise EvaluationError(
                "no campaign has ended yet" if campaign is None else f"no campaign {campaign}"
            )
        if row[4] is None:
            raise EvaluationError(f"campaign {row[0]} is still running")
        chosen = Campaign(*row)
        bounds = {"id": chosen.id, "since": chosen.started_at - MINUTE, "ended": chosen.ended_at}
        faults = [Fault(*r) for r in connection.execute(FAULTS_SQL, bounds).fetchall()]
        scores = [Scored(*r) for r in connection.execute(SCORES_SQL, bounds).fetchall()]
        folder = out_dir / f"campaign-{chosen.id}"
        folder.mkdir(parents=True, exist_ok=True)
        for choice in choose(chosen, faults, scores, margin_s):
            minute = {
                "since": choice.minute,
                "until": choice.minute + MINUTE,
                "reach_since": choice.minute - TRACE_REACH,
                "reach_until": choice.minute + MINUTE + TRACE_REACH,
            }
            lines = [_row(*r) for r in connection.execute(LINES_SQL, minute).fetchall()]
            ids = sorted({r[5] for r in lines if r[5] is not None})
            alerted = connection.execute(ALERTED_SQL, {"ids": ids}).fetchall()
            mine = [s for s in scores if s.start == choice.minute]
            fault = choice.fault
            case = {
                "about": "Recorded by `logad record-behaviour` from platform-db (ADR 0044);"
                " do not edit by hand.",
                "name": choice.name,
                "why": choice.why,
                "campaign": chosen.id,
                "minute": choice.minute.isoformat(),
                "fault": None
                if fault is None
                else {
                    "id": fault.id,
                    "scenario": fault.scenario,
                    "target": fault.target,
                    "started_at": _iso(fault.started_at),
                    "ended_at": _iso(fault.ended_at),
                },
                "known_wrong": choice.known_wrong,
                "windows_version": next((s.model_version for s in mine), None),
                "traces_version": next((v for _, v in alerted), None),
                "verdicts": {
                    "windows": sorted(s.service for s in mine if s.alert),
                    "traces": [trace_id for trace_id, _ in alerted],
                },
                "columns": COLUMNS,
                "lines": lines,
            }
            path = folder / f"{choice.name}.json"
            write_text(path, case_json(case))
            log.info("%s: %s, %d lines", path.name, choice.minute.isoformat(), len(lines))
            written.append(path)
    return written
