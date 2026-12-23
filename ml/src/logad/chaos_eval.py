"""How well the platform caught a chaos campaign's faults (task 5.6, ADR 0043).

Three records in platform-db are lined up:

- **What happened:** chaos-controller's faults (``chaos.faults``, ADR 0030): each one's
  scenario, and when it was injected and healed.
- **What the platform concluded:** the correlator's incidents and the anomalies each one
  took in (``incidents.*``, ADR 0041).
- **How long it was watching:** the minutes the detector scored (``detector.window_scores``,
  ADR 0036).

A fault's **span** runs from its injection to ``margin_s`` after it was healed: a restart
or a backlog outlasts the fault itself (the same margin labels the exported data, ADR
0032). An anomaly whose lines' time meets a fault's span is a **signal** of that fault.

- A fault is **detected** when an incident took a signal of it. Its **time-to-detect**
  runs from its injection to the first such signal's arrival in an incident.
- An incident is **matched** when one of its anomalies is a signal of some fault; one
  started during the campaign and matched with none is a **false alarm**.
- **Normal traffic** is the minutes the detector scored that meet no fault's span. Every
  alert in it is counted too, whichever incident took it (``normal_alerts``).

Matching is by the lines' own time, and timing by wall clocks: chaos-controller's for the
injection, the correlator's for the arrival. Both must be one clock, which they are when
everything runs in Compose.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from logad.files import write_json, write_text
from logad.shop import UnreachableError, conninfo, where

log = logging.getLogger(__name__)

#: The plan's target for the median time-to-detect (docs/PLAN.md, own-system metrics).
TARGET_MEDIAN_S = 60.0
#: How long after a fault was healed its symptoms still count as the fault (ADR 0043).
#: platform-api has the same rule (FAULT_MARGIN and meets_fault in platform_api/ground_truth.py,
#: ADR 0066, 0067), for an incident's faults and the drift chart: a change here changes it there.
DEFAULT_MARGIN_S = 120
#: The schemas the evaluation reads, and who writes each.
NEEDED = {
    "chaos.faults": "chaos-controller (`task up PROFILES=...,chaos`)",
    "incidents.incident_anomalies": "the correlator (`task up PROFILES=...,detector`)",
    "detector.window_scores": "the detector (`task up PROFILES=...,detector`)",
}
SEVERITIES = ("minor", "major", "critical")


class EvaluationError(ValueError):
    """Nothing to evaluate: no such campaign, one still running, or a schema missing."""


# ---------------------------------------------------------------- what was read


@dataclass(frozen=True)
class Campaign:
    id: int
    seed: int
    status: str  # ended, stopped, failed or aborted (chaos.campaigns)
    started_at: datetime
    ended_at: datetime

    @property
    def hours(self) -> float:
        return (self.ended_at - self.started_at) / timedelta(hours=1)


@dataclass(frozen=True)
class Fault:
    id: int
    scenario: str
    target: str
    status: str
    started_at: datetime | None  # null: it was never injected
    ended_at: datetime | None  # null: the controller died while it ran


@dataclass(frozen=True)
class Signal:
    """An anomaly an incident took (incidents.incident_anomalies)."""

    anomaly_id: str
    incident_id: str
    kind: str  # window or trace
    start: datetime  # the lines' own time
    end: datetime  # a window's end is excluded, a trace's last line included
    services: tuple[str, ...]
    joined_at: datetime  # the correlator's clock

    def meets(self, since: datetime, until: datetime) -> bool:
        """Whether the anomaly's lines' time meets [since, until]."""
        reaches = self.end > since if self.kind == "window" else self.end >= since
        return self.start <= until and reaches


@dataclass(frozen=True)
class Incident:
    incident_id: str
    severity: str
    status: str
    started_at: datetime  # its anomalies' earliest start, the lines' time
    opened_at: datetime
    resolved_at: datetime | None
    services: tuple[str, ...]
    windows: int
    traces: int
    top_unseen: str | None  # the unseen key with the most lines, if any


@dataclass(frozen=True)
class Observed:
    """Everything the evaluation reads for one campaign."""

    campaign: Campaign
    faults: list[Fault]
    incidents: list[Incident]  # started during the campaign, or with a signal in it
    signals: list[Signal]  # whose lines' time meets the campaign, plus its margin
    scored_minutes: list[datetime]  # the minutes the detector scored, by their start
    source: str = ""


# ---------------------------------------------------------------- the numbers


def quantile(values: Sequence[float], q: float) -> float | None:
    """The q-quantile by linear interpolation between the closest ranks (NumPy's default)."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def wilson(successes: int, trials: int, z: float = 1.96) -> tuple[float, float] | None:
    """The Wilson score interval of a proportion (95 % by default): unlike p ± z·se it
    stays within 0 to 1 and is not a single point at 0 % or 100 %."""
    if trials == 0:
        return None
    p = successes / trials
    spread = z * z / trials
    centre = (p + spread / 2) / (1 + spread)
    half = z * math.sqrt(p * (1 - p) / trials + spread / (4 * trials)) / (1 + spread)
    # It holds p; at 0 % or 100 % rounding could put an end a hair past it.
    return min(p, max(0.0, centre - half)), max(p, min(1.0, centre + half))


def _ratio(part: int, whole: int) -> float | None:
    return part / whole if whole else None


@dataclass(frozen=True)
class FaultResult:
    fault: Fault
    since: datetime  # its span
    until: datetime
    first: Signal | None  # the signal that reached an incident first
    incidents: list[str]  # those that took a signal of it, in the order they did

    @property
    def detected(self) -> bool:
        return self.first is not None

    @property
    def time_to_detect_s(self) -> float | None:
        if self.first is None or self.fault.started_at is None:
            return None
        return (self.first.joined_at - self.fault.started_at).total_seconds()

    @property
    def waited_s(self) -> float | None:
        """From the injection to the first signal's end, in the lines' time: waiting for
        the minute to close, or the request to finish."""
        if self.first is None or self.fault.started_at is None:
            return None
        return max(0.0, (self.first.end - self.fault.started_at).total_seconds())


def match_faults(observed: Observed, margin_s: int) -> tuple[list[FaultResult], list[Fault]]:
    """Each injected fault with its signals; and the faults never injected."""
    margin = timedelta(seconds=margin_s)
    results: list[FaultResult] = []
    never: list[Fault] = []
    for fault in observed.faults:
        if fault.started_at is None:
            never.append(fault)
            continue
        since = fault.started_at
        until = (fault.ended_at or observed.campaign.ended_at) + margin
        signals = sorted(
            (s for s in observed.signals if s.meets(since, until)),
            key=lambda s: (s.joined_at, s.anomaly_id),
        )
        incidents = list(dict.fromkeys(s.incident_id for s in signals))
        results.append(FaultResult(fault, since, until, signals[0] if signals else None, incidents))
    return results, never


def _minute_meets(start: datetime, results: Iterable[FaultResult]) -> bool:
    end = start + timedelta(minutes=1)
    return any(start <= r.until and end > r.since for r in results)


def _normal_alerts(
    observed: Observed, results: Sequence[FaultResult], normal: Iterable[datetime]
) -> dict[str, Any]:
    """Every alert in normal traffic, whichever incident took it: the window alerts in
    normal minutes, by service, and the trace alerts that meet no fault's span. An alert
    that joins an incident a fault's symptoms are in makes no false alarm, so with faults
    a few minutes apart the incidents alone understate the noise."""
    quiet = set(normal)
    campaign = observed.campaign
    windows = {name: 0 for s in observed.signals if s.kind == "window" for name in s.services}
    traces = 0
    for s in observed.signals:
        if s.kind == "window":
            if s.start in quiet:
                for name in s.services:
                    windows[name] += 1
        elif campaign.started_at <= s.start < campaign.ended_at and not any(
            s.meets(r.since, r.until) for r in results
        ):
            traces += 1
    return {"windows": dict(sorted(windows.items())), "traces": traces}


def evaluate(observed: Observed, margin_s: int = DEFAULT_MARGIN_S) -> dict[str, Any]:
    """The report (JSON-ready) of one campaign: every fault and incident, and the numbers."""
    campaign = observed.campaign
    results, never = match_faults(observed, margin_s)
    faults_of: dict[str, list[int]] = {}
    for r in results:
        for incident_id in r.incidents:
            faults_of.setdefault(incident_id, []).append(r.fault.id)
    by_id = {i.incident_id: i for i in observed.incidents}
    own = [i for i in observed.incidents if campaign.started_at <= i.started_at < campaign.ended_at]
    false_alarms = [i for i in own if i.incident_id not in faults_of]

    detected = [r for r in results if r.detected]
    times = [t for r in detected if (t := r.time_to_detect_s) is not None]
    waits = [w for r in detected if (w := r.waited_s) is not None]
    normal = [m for m in observed.scored_minutes if not _minute_meets(m, results)]
    campaign_minutes = int((campaign.ended_at - campaign.started_at) // timedelta(minutes=1))
    normal_hours = len(normal) / 60
    median = quantile(times, 0.5)

    scenarios: dict[str, dict[str, Any]] = {}
    for name in sorted({r.fault.scenario for r in results}):
        mine = [r for r in results if r.fault.scenario == name]
        found = [t for r in mine if (t := r.time_to_detect_s) is not None]
        severities = [by_id[i].severity for r in mine for i in r.incidents[:1] if i in by_id]
        scenarios[name] = {
            "faults": len(mine),
            "detected": len(found),
            "recall": _ratio(len(found), len(mine)),
            "median_s": quantile(found, 0.5),
            "max_s": max(found, default=None),
            "incidents": len({i for r in mine for i in r.incidents}),
            "severities": {s: severities.count(s) for s in SEVERITIES if s in severities},
        }

    summary = {
        "faults": len(results),
        "detected": len(detected),
        "recall": _ratio(len(detected), len(results)),
        "recall_ci95": wilson(len(detected), len(results)),
        "incidents": len(own),
        "matched": len(own) - len(false_alarms),
        "precision": _ratio(len(own) - len(false_alarms), len(own)),
        "precision_ci95": wilson(len(own) - len(false_alarms), len(own)),
        "false_alarms": len(false_alarms),
        "normal_hours": normal_hours,
        "false_alarms_per_hour": len(false_alarms) / normal_hours if normal else None,
        "normal_alerts": _normal_alerts(observed, results, normal),
        "time_to_detect_s": {
            "median": median,
            "p90": quantile(times, 0.9),
            "max": max(times, default=None),
            "target_median": TARGET_MEDIAN_S,
            "met": None if median is None else median <= TARGET_MEDIAN_S,
            "waited_median": quantile(waits, 0.5),
            "pipeline_median": quantile([t - w for t, w in zip(times, waits, strict=True)], 0.5),
            "negative": sum(t < 0 for t in times),
        },
    }
    return {
        "campaign": {
            "id": campaign.id,
            "seed": campaign.seed,
            "status": campaign.status,
            "started_at": campaign.started_at.isoformat(),
            "ended_at": campaign.ended_at.isoformat(),
            "hours": campaign.hours,
        },
        "source": observed.source,
        "margin_s": margin_s,
        "coverage": {
            "campaign_minutes": campaign_minutes,
            "scored_minutes": len(observed.scored_minutes),
            "normal_minutes": len(normal),
        },
        "summary": summary,
        "scenarios": scenarios,
        "faults": [_fault_row(r, by_id) for r in results],
        "never_injected": [{"id": f.id, "scenario": f.scenario, "status": f.status} for f in never],
        "incidents": [
            {
                "incident_id": i.incident_id,
                "severity": i.severity,
                "status": i.status,
                "started_at": i.started_at.isoformat(),
                "opened_at": i.opened_at.isoformat(),
                "resolved_at": None if i.resolved_at is None else i.resolved_at.isoformat(),
                "services": list(i.services),
                "windows": i.windows,
                "traces": i.traces,
                "top_unseen": i.top_unseen,
                "faults": faults_of.get(i.incident_id, []),
            }
            for i in own
        ],
    }


def _fault_row(result: FaultResult, incidents: Mapping[str, Incident]) -> dict[str, Any]:
    fault, first = result.fault, result.first
    return {
        "id": fault.id,
        "scenario": fault.scenario,
        "target": fault.target,
        "status": fault.status,
        "started_at": result.since.isoformat(),  # its injection
        "ended_at": None if fault.ended_at is None else fault.ended_at.isoformat(),
        "detected": result.detected,
        "time_to_detect_s": result.time_to_detect_s,
        "first_signal": None
        if first is None
        else {"kind": first.kind, "services": list(first.services), "anomaly_id": first.anomaly_id},
        "incidents": [
            {"incident_id": i, "severity": incidents[i].severity if i in incidents else None}
            for i in result.incidents
        ],
    }


# ---------------------------------------------------------------- the results page


def _clock(iso: str | None) -> str:
    return "-" if iso is None else iso[11:19]


def _seconds(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f} s"


def _share(value: float | None, interval: Sequence[float] | None = None) -> str:
    if value is None:
        return "-"
    text = f"{value * 100:.0f} %"
    if interval is not None:
        text += f" (95 % CI {interval[0] * 100:.0f} to {interval[1] * 100:.0f} %)"
    return text


def _signal(first: Mapping[str, Any] | None) -> str:
    if first is None:
        return "-"
    return f"{first['kind']}: {', '.join(first['services'])}"


def _severities(incidents: Sequence[Mapping[str, Any]]) -> str:
    return ", ".join(f"`{i['incident_id'][:8]}` {i['severity'] or '?'}" for i in incidents) or "-"


def results_markdown(report: Mapping[str, Any]) -> str:
    """docs/results/chaos-eval.md, from the report (never edited by hand)."""
    c, s, cov = report["campaign"], report["summary"], report["coverage"]
    ttd = s["time_to_detect_s"]
    target = (
        "-"
        if ttd["met"] is None
        else f"≤ {ttd['target_median']:.0f} s: {'met' if ttd['met'] else '**not met**'}"
    )
    per_hour = s["false_alarms_per_hour"]
    quiet = s["normal_alerts"]
    windows = ", ".join(f"{name} {n}" for name, n in quiet["windows"].items()) or "none"
    lines = [
        "# Chaos evaluation",
        "",
        "<!-- Written by `task chaos:eval` from platform-db (ml/reports/chaos/); do not edit"
        " by hand. -->",
        "",
        f"Campaign {c['id']} (seed {c['seed']}, {c['status']}): {s['faults']} faults on"
        f" {c['started_at'][:10]}, {_clock(c['started_at'])} to {_clock(c['ended_at'])} UTC"
        f" ({c['hours']:.1f} h), each followed by a quiet gap. Every fault's symptoms are"
        f" matched with the incidents the platform opened, in the lines' own time; a fault's"
        f" span runs from its injection to {report['margin_s']} s after it was healed. How,"
        " and why: [ADR 0043](../adr/0043-chaos-evaluation.md).",
        "",
        "## Summary",
        "",
        "| Metric | Value | Target |",
        "| --- | --- | --- |",
        f"| Incident recall | {s['detected']} of {s['faults']} faults:"
        f" {_share(s['recall'], s['recall_ci95'])} | |",
        f"| Incident precision | {s['matched']} of {s['incidents']} incidents:"
        f" {_share(s['precision'], s['precision_ci95'])} | |",
        "| False alarms per hour of normal traffic | "
        + ("-" if per_hour is None else f"{per_hour:.2f}")
        + f" ({s['false_alarms']} in {s['normal_hours']:.1f} h) | |",
        f"| Alerts in normal minutes | windows: {windows} (of {cov['normal_minutes']} minutes"
        f" each); traces: {quiet['traces']} | |",
        f"| Time-to-detect, median | {_seconds(ttd['median'])} | {target} |",
        f"| Time-to-detect, p90 | {_seconds(ttd['p90'])} | |",
        f"| Time-to-detect, slowest | {_seconds(ttd['max'])} | |",
        "",
        "Time-to-detect runs from the fault's injection (chaos-controller's clock) to the"
        " moment an incident took its first signal (the correlator's clock). Of that, the"
        f" median wait for the signal's lines to end is {_seconds(ttd['waited_median'])}"
        " (a minute must close, a request finish), and the median from there to the incident"
        f" is {_seconds(ttd['pipeline_median'])} (the detector's 15 s watermark, judging,"
        " Kafka).",
    ]
    if ttd["negative"]:
        lines += [
            "",
            f"**Warning:** {ttd['negative']} time-to-detect values are negative: the"
            " correlator's clock is behind chaos-controller's. Run both in Compose.",
        ]
    lines += [
        "",
        "## Per scenario",
        "",
        "| Scenario | Faults | Detected | Median time-to-detect | Slowest | Incidents |"
        " First incident's severity |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, sc in report["scenarios"].items():
        severity = ", ".join(f"{k}: {v}" for k, v in sc["severities"].items()) or "-"
        lines.append(
            f"| {name} | {sc['faults']} | {sc['detected']} | {_seconds(sc['median_s'])}"
            f" | {_seconds(sc['max_s'])} | {sc['incidents']} | {severity} |"
        )
    lines += [
        "",
        "_Incidents_: distinct incidents that took a signal of the scenario's faults. More than"
        " one per fault means the symptoms paused for 3 judged minutes and came back."
        " _First incident's severity_: how severe the first incident of each fault ended up.",
        "",
        "## Every fault",
        "",
        "| Fault | Scenario | Target | Injected (UTC) | Healed | Time-to-detect | First signal"
        " | Incidents |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for f in report["faults"]:
        ttd_cell = _seconds(f["time_to_detect_s"]) if f["detected"] else "**missed**"
        lines.append(
            f"| {f['id']} | {f['scenario']} | {f['target']} | {_clock(f['started_at'])}"
            f" | {_clock(f['ended_at'])} | {ttd_cell} | {_signal(f['first_signal'])}"
            f" | {_severities(f['incidents'])} |"
        )
    if report["never_injected"]:
        never = ", ".join(
            f"{f['id']} ({f['scenario']}, {f['status']})" for f in report["never_injected"]
        )
        lines += ["", f"Never injected, so not counted: {never}."]
    alarms = [i for i in report["incidents"] if not i["faults"]]
    lines += ["", "## False alarms", ""]
    if alarms:
        lines += [
            "| Incident | Lines from (UTC) | Severity | Services | Minutes | Requests |"
            " Most frequent unseen key |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for i in alarms:
            unseen = f"`{i['top_unseen']}`" if i["top_unseen"] else "-"
            lines.append(
                f"| `{i['incident_id'][:8]}` | {_clock(i['started_at'])} | {i['severity']}"
                f" | {', '.join(i['services'])} | {i['windows']} | {i['traces']} | {unseen} |"
            )
    else:
        lines.append("None: every incident of the campaign took a signal of some fault.")
    lines += [
        "",
        "An incident is a false alarm only when it took no signal of any fault. An alert in a"
        " normal minute that joined an incident still open after a fault, or that opened one"
        " a fault's symptoms joined later, is not counted here. With faults a few minutes"
        " apart, most such alerts end up like that, so this count understates the noise."
        " The summary's _Alerts in normal minutes_ counts every alert outside the faults'"
        " spans, whichever incident took it.",
    ]
    coverage = _ratio(cov["scored_minutes"], cov["campaign_minutes"])
    lines += [
        "",
        "## How much was watched",
        "",
        f"The detector scored {cov['scored_minutes']} of the campaign's"
        f" {cov['campaign_minutes']} minutes ({_share(coverage)}); {cov['normal_minutes']} of"
        " them meet no fault's span: the normal traffic false alarms are counted against."
        " A minute it did not score (a stopped stack, a laptop asleep) counts as neither.",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- platform-db

CAMPAIGN_SQL = "SELECT id, seed, status, started_at, ended_at FROM chaos.campaigns WHERE id = %s"
LATEST_SQL = """
SELECT id, seed, status, started_at, ended_at FROM chaos.campaigns WHERE ended_at IS NOT NULL
ORDER BY started_at DESC, id DESC LIMIT 1
"""

FAULTS_SQL = """
SELECT id, scenario, target, status, started_at, ended_at FROM chaos.faults
WHERE campaign_id = %(id)s ORDER BY id
"""

SIGNALS_SQL = """
SELECT anomaly_id, incident_id, kind, start_at, end_at, services, joined_at
FROM incidents.incident_anomalies
WHERE start_at <= %(until)s AND end_at >= %(since)s
ORDER BY joined_at, anomaly_id
"""

INCIDENTS_SQL = """
SELECT incident_id, severity, status, started_at, opened_at, resolved_at, services, windows,
       traces, unseen->0->>'key'
FROM incidents.incidents
WHERE (started_at >= %(since)s AND started_at < %(ended)s) OR incident_id = ANY(%(ids)s)
ORDER BY started_at, incident_id
"""

MINUTES_SQL = """
SELECT DISTINCT start_at FROM detector.window_scores
WHERE start_at >= %(since)s AND start_at < %(ended)s ORDER BY start_at
"""


def read_campaign(
    database_url: str, campaign: int | None = None, margin_s: int = DEFAULT_MARGIN_S
) -> Observed:
    """One campaign's faults, incidents, signals and scored minutes; by default the latest
    campaign that has ended. Needs the `platform` extra (psycopg)."""
    import psycopg  # only the commands that read platform-db need it

    try:
        connected = psycopg.connect(conninfo(database_url), connect_timeout=10)
    except psycopg.OperationalError as error:
        raise UnreachableError(
            f"platform-db at {where(database_url)} is not answering; start it with"
            f" `task up PROFILES=pipeline` ({str(error).strip()})"
        ) from error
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
        bounds = {
            "id": chosen.id,
            "since": chosen.started_at,
            "ended": chosen.ended_at,
            "until": chosen.ended_at + timedelta(seconds=margin_s),
        }
        faults = [Fault(*r) for r in connection.execute(FAULTS_SQL, bounds).fetchall()]
        signals = [
            Signal(a, i, kind, start, end, tuple(services), joined)
            for a, i, kind, start, end, services, joined in connection.execute(
                SIGNALS_SQL, bounds
            ).fetchall()
        ]
        ids = sorted({s.incident_id for s in signals})
        incidents = [
            Incident(i, sev, status, started, opened, resolved, tuple(svc), w, t, unseen)
            for i, sev, status, started, opened, resolved, svc, w, t, unseen in connection.execute(
                INCIDENTS_SQL, {**bounds, "ids": ids}
            ).fetchall()
        ]
        minutes = [r[0] for r in connection.execute(MINUTES_SQL, bounds).fetchall()]
    return Observed(chosen, faults, incidents, signals, minutes, where(database_url))


def evaluate_campaign(
    database_url: str,
    results_path: Path,
    report_dir: Path,
    *,
    campaign: int | None = None,
    margin_s: int = DEFAULT_MARGIN_S,
) -> dict[str, Any]:
    """Reads one campaign from platform-db, writes the report (JSON, in `report_dir`) and
    the results page; returns the report."""
    observed = read_campaign(database_url, campaign, margin_s)
    log.info("evaluating campaign %d from %s", observed.campaign.id, observed.source)
    report = evaluate(observed, margin_s)
    report_dir.mkdir(parents=True, exist_ok=True)
    write_json(report_dir / f"campaign-{observed.campaign.id}.json", report)
    results_path.parent.mkdir(parents=True, exist_ok=True)
    write_text(results_path, results_markdown(report))
    return report
