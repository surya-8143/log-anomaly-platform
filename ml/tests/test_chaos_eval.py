"""Tests for the chaos evaluation (logad.chaos_eval, logad chaos-eval, ADR 0043).

Most give the evaluation what it reads, made up here. The last group reads a real
Postgres migrated by chaos-controller, the detector and the correlator, its incidents
written by the correlator's own core and Store, as platform-db is in the stack.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from hypothesis import given
from hypothesis import strategies as st

from chaos_controller.cli import migrate as migrate_chaos
from correlator.cli import migrate as migrate_correlator
from correlator.correlate import Correlator
from correlator.store import Store as IncidentStore
from correlator_testing import ORDERS, PAYMENTS, SF, T0, trace, window
from detector.cli import migrate as migrate_detector
from ingestor_testing import database_container
from logad import cli
from logad.chaos_eval import (
    Campaign,
    EvaluationError,
    Fault,
    Incident,
    Observed,
    Signal,
    evaluate,
    quantile,
    read_campaign,
    results_markdown,
    wilson,
)
from logad.shop import conninfo

S = timedelta(seconds=1)
MINUTE = timedelta(minutes=1)
CAMPAIGN = Campaign(id=7, seed=42, status="ended", started_at=T0, ended_at=T0 + 60 * MINUTE)


def at(seconds: float) -> datetime:
    """T0 + `seconds`: the campaign starts at T0 (10:00 UTC) and lasts an hour."""
    return T0 + seconds * S


def fault(
    fault_id: int,
    start_s: float | None,
    end_s: float | None,
    scenario: str = "db_outage",
    status: str = "ended",
) -> Fault:
    return Fault(
        fault_id,
        scenario,
        "orders-db",
        status,
        None if start_s is None else at(start_s),
        None if end_s is None else at(end_s),
    )


def signal(
    incident_id: str, kind: str, start_s: float, end_s: float, joined_s: float, *services: str
) -> Signal:
    """An anomaly the incident took: its lines from `start_s` to `end_s`, taken at `joined_s`."""
    return Signal(
        f"{incident_id}-{kind}-{start_s}",
        incident_id,
        kind,
        at(start_s),
        at(end_s),
        services or (ORDERS,),
        at(joined_s),
    )


def incident(incident_id: str, start_s: float, severity: str = "major") -> Incident:
    return Incident(
        incident_id,
        severity,
        "resolved",
        at(start_s),
        at(start_s + 80),
        at(start_s + 400),
        (ORDERS,),
        1,
        0,
        None,
    )


def minutes(first: int, last: int) -> list[datetime]:
    return [T0 + m * MINUTE for m in range(first, last)]


def observed(
    faults: Iterable[Fault],
    incidents: Iterable[Incident] = (),
    signals: Iterable[Signal] = (),
    scored: Sequence[datetime] | None = None,
) -> Observed:
    """What the evaluation reads; by default the detector scored every minute of the hour."""
    return Observed(
        CAMPAIGN,
        list(faults),
        list(incidents),
        list(signals),
        minutes(0, 60) if scored is None else list(scored),
    )


# ---------------------------------------------------------------- matching


def test_a_fault_is_detected_when_its_first_signal_reaches_an_incident() -> None:
    report = evaluate(
        observed(
            [fault(1, 130, 190)],
            [incident("a", 120)],
            [
                signal("a", "window", 120, 180, 196),
                signal("a", "trace", 150, 150.013, 170, SF, ORDERS),
            ],
        )
    )
    found = report["faults"][0]
    assert found["detected"]
    assert found["time_to_detect_s"] == 40  # the request's anomaly arrived first, at 170
    assert found["first_signal"]["kind"] == "trace"
    assert found["first_signal"]["services"] == [SF, ORDERS]
    assert found["incidents"] == [{"incident_id": "a", "severity": "major"}]
    assert report["summary"]["recall"] == 1.0


def test_a_signal_counts_until_the_margin_after_healing() -> None:
    late = [signal("a", "window", 240, 300, 316)]  # the minute after the fault's
    for margin, detected in ((120, True), (60, False)):
        report = evaluate(observed([fault(1, 100, 160)], [incident("a", 240)], late), margin)
        assert report["faults"][0]["detected"] is detected
        assert report["summary"]["false_alarms"] == (0 if detected else 1)
        assert report["margin_s"] == margin


def test_a_minute_that_ends_as_the_fault_starts_is_no_signal_of_it() -> None:
    since, until = at(120), at(300)
    assert not signal("a", "window", 60, 120, 136).meets(since, until)
    assert signal("a", "window", 60, 121, 136).meets(since, until)
    assert signal("a", "trace", 119.9, 120, 125).meets(since, until)  # its last line, included
    assert signal("a", "window", 300, 360, 376).meets(since, until)
    assert not signal("a", "window", 301, 361, 376).meets(since, until)


def test_an_incident_with_no_signal_of_any_fault_is_a_false_alarm() -> None:
    report = evaluate(
        observed(
            [fault(1, 600, 660)],
            [incident("hit", 600), incident("alarm", 1800, "minor")],
            [signal("hit", "window", 600, 660, 676), signal("alarm", "window", 1800, 1860, 1876)],
        )
    )
    summary = report["summary"]
    assert (summary["incidents"], summary["matched"], summary["false_alarms"]) == (2, 1, 1)
    assert summary["precision"] == 0.5
    assert [i["faults"] for i in report["incidents"]] == [[1], []]
    # The fault's span, 10:10 to 10:11 plus 2 min, meets the minutes 10:10 to 10:13.
    assert report["coverage"] == {
        "campaign_minutes": 60,
        "scored_minutes": 60,
        "normal_minutes": 56,
    }
    assert summary["normal_hours"] == pytest.approx(56 / 60)
    assert summary["false_alarms_per_hour"] == pytest.approx(60 / 56)


def test_every_alert_in_normal_minutes_is_counted_whichever_incident_took_it() -> None:
    # The fault's span runs from 10:10 to 10:13 (healed at 10:11, plus 2 min).
    report = evaluate(
        observed(
            [fault(1, 600, 660)],
            [incident("a", 480)],
            [
                signal("a", "trace", -30, -29.9, -10, SF),  # before the campaign
                signal("a", "window", 480, 540, 556, SF),  # 10:08: opens what the fault joins
                signal("a", "window", 600, 660, 676, ORDERS),  # the fault's own
                signal("a", "trace", 610, 610.1, 630, SF, ORDERS),  # the fault's own
                signal("a", "trace", 770, 790, 805, SF),  # its last line before 10:13
                signal("a", "window", 840, 900, 916, SF),  # 10:14: after the span
                signal("a", "trace", 900, 900.2, 920, SF),  # after the span
            ],
        )
    )
    summary = report["summary"]
    assert summary["false_alarms"] == 0  # the one incident took the fault's signals
    assert summary["normal_alerts"] == {"windows": {ORDERS: 0, SF: 2}, "traces": 1}


def test_minutes_the_detector_did_not_score_are_not_normal_traffic() -> None:
    report = evaluate(
        observed(
            [], [incident("alarm", 60)], [signal("alarm", "window", 60, 120, 136)], minutes(0, 30)
        )
    )
    assert report["coverage"]["scored_minutes"] == report["coverage"]["normal_minutes"] == 30
    assert report["summary"]["false_alarms_per_hour"] == 2.0
    assert (report["summary"]["recall"], report["summary"]["recall_ci95"]) == (None, None)
    assert report["summary"]["time_to_detect_s"]["met"] is None


def test_no_scored_minute_gives_no_false_alarm_rate() -> None:
    report = evaluate(observed([], scored=[]))
    assert report["summary"]["false_alarms_per_hour"] is None


def test_symptoms_that_join_an_incident_already_open_still_detect_the_fault() -> None:
    report = evaluate(
        observed(
            [fault(1, 300, 360)],
            [incident("early", 60)],
            [signal("early", "window", 60, 120, 136), signal("early", "trace", 310, 310.1, 330)],
        )
    )
    assert report["faults"][0]["time_to_detect_s"] == 30
    assert report["summary"]["false_alarms"] == 0  # it took a signal of the fault


def test_an_incident_from_before_the_campaign_detects_but_is_not_counted() -> None:
    report = evaluate(
        observed(
            [fault(1, 60, 120)], [incident("old", -100)], [signal("old", "window", 60, 120, 136)]
        )
    )
    summary = report["summary"]
    assert summary["detected"] == 1
    assert (summary["incidents"], summary["precision"]) == (0, None)
    assert report["incidents"] == []


def test_a_fault_never_injected_is_listed_but_not_counted() -> None:
    report = evaluate(
        observed(
            [fault(1, None, None, status="failed"), fault(2, 3000, None, status="aborted")],
            [incident("a", 3540)],
            [signal("a", "window", 3540, 3600, 3616)],
        )
    )
    assert report["never_injected"] == [{"id": 1, "scenario": "db_outage", "status": "failed"}]
    assert report["summary"]["faults"] == 1
    # The controller died while fault 2 ran: its span runs to the campaign's end.
    assert report["faults"][0]["ended_at"] is None
    assert report["faults"][0]["time_to_detect_s"] == 616


def test_each_scenario_gets_its_own_numbers() -> None:
    report = evaluate(
        observed(
            [fault(1, 100, 160), fault(2, 1000, 1060), fault(3, 2000, 2060, "payments_crash")],
            [incident("d", 60), incident("p1", 1980, "critical"), incident("p2", 2150)],
            [
                signal("d", "window", 60, 120, 150),
                signal("p1", "window", 1980, 2040, 2080, PAYMENTS),
                signal("p2", "trace", 2150, 2150.1, 2170, PAYMENTS),
            ],
        )
    )
    assert report["scenarios"] == {
        "db_outage": {
            "faults": 2,
            "detected": 1,
            "recall": 0.5,
            "median_s": 50.0,
            "max_s": 50.0,
            "incidents": 1,
            "severities": {"major": 1},
        },
        "payments_crash": {
            "faults": 1,
            "detected": 1,
            "recall": 1.0,
            "median_s": 80.0,
            "max_s": 80.0,
            "incidents": 2,  # the symptoms paused, then came back
            "severities": {"critical": 1},
        },
    }
    assert [f["detected"] for f in report["faults"]] == [True, False, True]
    times = report["summary"]["time_to_detect_s"]
    assert (times["median"], times["max"]) == (65.0, 80.0)


def test_time_to_detect_is_waiting_for_the_lines_then_the_pipeline() -> None:
    def times(joined_s: float) -> dict[str, Any]:
        report = evaluate(
            observed(
                [fault(1, 130, 190)],
                [incident("a", 120)],
                [signal("a", "window", 120, 180, joined_s)],
            )
        )
        result: dict[str, Any] = report["summary"]["time_to_detect_s"]
        return result

    slow = times(196)  # the minute closed 50 s after the injection; 16 s later, an incident
    assert (slow["median"], slow["waited_median"], slow["pipeline_median"]) == (66, 50, 16)
    assert (slow["met"], slow["negative"]) == (False, 0)
    assert times(185)["met"] is True
    assert times(120)["negative"] == 1  # the correlator's clock is behind the controller's


# ---------------------------------------------------------------- the numbers


def test_quantiles_interpolate_between_ranks() -> None:
    assert quantile([], 0.5) is None
    assert quantile([7.0], 0.9) == 7.0
    assert quantile([4.0, 1.0, 3.0, 2.0], 0.5) == 2.5
    assert quantile([float(v) for v in range(10, 101, 10)], 0.9) == pytest.approx(91.0)


def test_wilson_intervals_are_not_a_point_at_0_or_100_percent() -> None:
    assert wilson(0, 0) is None
    assert wilson(20, 20) == pytest.approx((0.8389, 1.0), abs=1e-4)
    assert wilson(0, 20) == pytest.approx((0.0, 0.1611), abs=1e-4)
    assert wilson(1, 2) == pytest.approx((0.0945, 0.9055), abs=1e-4)


@given(st.integers(0, 300), st.integers(1, 300))
def test_a_wilson_interval_holds_its_proportion(successes: int, trials: int) -> None:
    successes = min(successes, trials)
    interval = wilson(successes, trials)
    assert interval is not None
    low, high = interval
    assert 0.0 <= low <= successes / trials <= high <= 1.0


# ---------------------------------------------------------------- the page


def test_the_page_shows_the_numbers_every_fault_and_every_false_alarm() -> None:
    hit, alarm = "a" * 32, "f" * 32
    page = results_markdown(
        evaluate(
            observed(
                [fault(1, 130, 190), fault(2, 1000, 1060, "slow_payments")],
                [incident(hit, 120), incident(alarm, 1800, "minor")],
                [
                    signal(hit, "trace", 150, 150.01, 170, SF, ORDERS),
                    signal(alarm, "window", 1800, 1860, 1876, SF),
                ],
            )
        )
    )
    assert "Campaign 7 (seed 42, ended): 2 faults on 2026-12-21, 10:00:00 to 11:00:00" in page
    assert "| Incident recall | 1 of 2 faults: 50 % (95 % CI 9 to 91 %) | |" in page
    assert "| Incident precision | 1 of 2 incidents: 50 %" in page
    assert "| db_outage | 1 | 1 | 40 s | 40 s | 1 | major: 1 |" in page
    assert "The detector scored 60 of the campaign's 60 minutes (100 %); 52 of them" in page
    assert "| Time-to-detect, median | 40 s | ≤ 60 s: met |" in page
    assert f"| Alerts in normal minutes | windows: {SF} 1 (of 52 minutes each); traces: 0 |" in page
    assert "so this count understates the noise" in page
    assert (
        "| 1 | db_outage | orders-db | 10:02:10 | 10:03:10 | 40 s"
        f" | trace: {SF}, {ORDERS} | `aaaaaaaa` major |"
    ) in page
    assert "| 2 | slow_payments | orders-db | 10:16:40 | 10:17:40 | **missed** | - | - |" in page
    assert f"| `ffffffff` | 10:30:00 | minor | {ORDERS} | 1 | 0 | - |" in page
    assert "Warning" not in page
    assert page.endswith(".\n")


def test_the_page_says_when_there_is_no_false_alarm_and_when_clocks_disagree() -> None:
    page = results_markdown(
        evaluate(
            observed(
                [fault(1, 130, 190)], [incident("a", 120)], [signal("a", "trace", 130, 131, 129)]
            )
        )
    )
    assert "None: every incident of the campaign took a signal of some fault." in page
    assert "| Alerts in normal minutes | windows: none (of 56 minutes each); traces: 0 |" in page
    assert "**Warning:** 1 time-to-detect values are negative" in page


# ---------------------------------------------------------------- a real platform-db


def _execute(url: str, sql: str, *params: Any) -> tuple[Any, ...] | None:
    """Runs one statement on its own (CREATE DATABASE takes no transaction)."""
    with psycopg.connect(conninfo(url), autocommit=True) as connection:
        cursor = connection.execute(sql.encode(), params or None)
        return cursor.fetchone() if cursor.description else None


def _campaign(url: str, start_s: float, end_s: float | None, status: str) -> int:
    row = _execute(
        url,
        "INSERT INTO chaos.campaigns (seed, scenarios, gap_min_s, gap_max_s, plan, started_at,"
        " planned_end, ended_at, status) VALUES (42, '[]', 1, 2, '{}', %s, %s, %s, %s)"
        " RETURNING id",
        at(start_s),
        at(start_s + 1200),
        None if end_s is None else at(end_s),
        status,
    )
    assert row is not None
    return int(row[0])


def _fault(
    url: str, campaign: int, scenario: str, span: tuple[float, float] | None, status: str
) -> None:
    started, ended = (None, None) if span is None else (at(span[0]), at(span[1]))
    _execute(
        url,
        "INSERT INTO chaos.faults (scenario, target, params, duration_s, requested_at,"
        " started_at, ended_at, status, campaign_id) VALUES (%s, %s, '{}', 60, %s, %s, %s, %s,"
        " %s)",
        scenario,
        "orders-db",
        started or at(900),
        started,
        ended,
        status,
        campaign,
    )


def _scored(url: str, scored: Iterable[int], services: Iterable[str]) -> None:
    rows = [
        (T0 + m * MINUTE, service, T0 + (m + 1) * MINUTE, T0 + (m + 1) * MINUTE + 16 * S)
        for m in scored
        for service in services
    ]
    with psycopg.connect(conninfo(url)) as connection, connection.cursor() as cursor:
        cursor.executemany(
            b"INSERT INTO detector.window_scores (start_at, service, end_at, score, threshold,"
            b" alert, lines, errors, model_version, scored_at)"
            b" VALUES (%s, %s, %s, 1.0, 2.5, false, 40, 0, 2, %s)",
            rows,
        )


def _incidents(url: str) -> None:
    """Three incidents, as the correlator makes them from the detector's anomalies."""
    now = [T0]
    core = Correlator(clock=lambda: now[0])
    # Fault 1 (db_outage, 10:02:10 to 10:03:10): a request at 10:02:30 arrives first,
    # then orders' minute 10:02.
    now[0] = at(170)
    core.add(trace((SF, ORDERS), 150 * S, errors=2))
    now[0] = at(196)
    core.add(window(ORDERS, 2, errors=5))
    core.progress(T0 + 6 * MINUTE)  # 3 minutes past its last anomaly: resolved
    # A false alarm: the storefront's minute 10:06.
    now[0] = at(436)
    core.add(window(SF, 6))
    core.progress(T0 + 10 * MINUTE)
    # Fault 2 (payments_crash, 10:10 to 10:11): payments silent for the minute 10:10.
    now[0] = at(676)
    core.add(window(PAYMENTS, 10, lines=0))
    core.progress(T0 + 14 * MINUTE)
    store = IncidentStore(url)
    try:
        store.save(core.take())
    finally:
        store.close()


@pytest.fixture(scope="module")
def platform_db(docker: None) -> Iterator[str]:
    """platform-db as the stack has it after a 20-minute campaign: 2 faults injected and
    one that failed, 3 incidents (one a false alarm), and every minute scored but one."""
    with database_container() as database:
        url = database.url
        migrate_chaos(url)
        migrate_detector(url)
        migrate_correlator(url)
        campaign = _campaign(url, 0, 1200, "failed")
        _fault(url, campaign, "db_outage", (130, 190), "ended")
        _fault(url, campaign, "payments_crash", (600, 660), "ended")
        _fault(url, campaign, "error_spike", None, "failed")
        _scored(url, [m for m in range(20) if m != 15], (ORDERS, SF))
        _incidents(url)
        yield url


def test_an_evaluation_reads_what_the_platform_wrote(platform_db: str) -> None:
    report = evaluate(read_campaign(platform_db, 1))
    summary = report["summary"]
    assert report["campaign"]["status"] == "failed"
    assert (summary["faults"], summary["detected"]) == (2, 2)
    assert (summary["incidents"], summary["matched"], summary["false_alarms"]) == (3, 2, 1)
    assert [f["time_to_detect_s"] for f in report["faults"]] == [40, 76]
    assert [f["first_signal"]["kind"] for f in report["faults"]] == ["trace", "window"]
    assert [f["incidents"][0]["severity"] for f in report["faults"]] == ["major", "critical"]
    assert report["never_injected"] == [{"id": 3, "scenario": "error_spike", "status": "failed"}]
    # 19 minutes scored; the faults' spans meet 10:02-10:05 and 10:10-10:13.
    assert report["coverage"] == {
        "campaign_minutes": 20,
        "scored_minutes": 19,
        "normal_minutes": 11,
    }
    assert summary["false_alarms_per_hour"] == pytest.approx(60 / 11)
    alarm = next(i for i in report["incidents"] if not i["faults"])
    assert (alarm["started_at"], alarm["services"]) == (at(360).isoformat(), [SF])
    assert report["source"].endswith("/platform")
    assert "platform-test" not in json.dumps(report)  # no password


def test_by_default_the_latest_campaign_that_ended_is_evaluated(platform_db: str) -> None:
    running = _campaign(platform_db, 1300, None, "running")
    assert read_campaign(platform_db).campaign.id == 1
    with pytest.raises(EvaluationError, match=f"campaign {running} is still running"):
        read_campaign(platform_db, running)
    with pytest.raises(EvaluationError, match="no campaign 999"):
        read_campaign(platform_db, 999)


def test_a_platform_db_without_the_platform_s_schemas_is_refused(platform_db: str) -> None:
    _execute(platform_db, "CREATE DATABASE chaos_only")
    url = platform_db.rsplit("/", 1)[0] + "/chaos_only"
    migrate_chaos(url)
    with pytest.raises(EvaluationError, match=r"no incidents\.incident_anomalies: .*correlator"):
        read_campaign(url)
    migrate_detector(url)
    migrate_correlator(url)
    with pytest.raises(EvaluationError, match="no campaign has ended yet"):
        read_campaign(url)


def test_the_cli_writes_the_page_and_the_report(
    platform_db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    page = tmp_path / "docs" / "chaos-eval.md"
    reports = tmp_path / "reports"
    argv = ["chaos-eval", "--campaign", "1", "--database-url", platform_db]
    assert cli.main([*argv, "--results", str(page), "--report-dir", str(reports)]) == 0
    out = capsys.readouterr().out
    assert "campaign 1: 2 of 2 faults detected, 2 of 3 incidents matched a fault" in out
    assert "time-to-detect: median 58 s, p90 72 s, slowest 76 s" in out
    report = json.loads((reports / "campaign-1.json").read_text(encoding="utf-8"))
    assert page.read_text(encoding="utf-8") == results_markdown(report)


def test_the_cli_reports_an_unreachable_database_or_a_bad_margin(
    capsys: pytest.CaptureFixture[str],
) -> None:
    url = "postgresql://platform:x@127.0.0.1:1/platform"
    assert cli.main(["chaos-eval", "--database-url", url]) == 1
    assert "nothing evaluated: platform-db at 127.0.0.1:1/platform" in capsys.readouterr().out
    assert cli.main(["chaos-eval", "--margin", "-1"]) == 1
    assert "--margin is a number of seconds" in capsys.readouterr().out
