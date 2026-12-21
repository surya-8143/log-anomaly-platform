"""Tests for recording a campaign's minutes for the detector's behaviour tests
(logad.behaviour, logad record-behaviour, ADR 0044).

The first group chooses cases from made-up scores; the second reads a real Postgres
migrated by log-ingestor, chaos-controller and the detector, its lines stored through
log-ingestor's own Store, as platform-db is in the stack.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from chaos_controller.cli import migrate as migrate_chaos
from detector.cli import migrate as migrate_detector
from ingestor_testing import database_container
from log_ingestor.events import LogEvent
from log_ingestor.store import Store
from logad import cli
from logad.behaviour import Choice, Scored, case_json, choose, record_campaign
from logad.chaos_eval import Campaign, Fault
from logad.shop import conninfo

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
S = timedelta(seconds=1)
FRONT, ORDERS, PAYMENTS = "shop-storefront", "shop-orders", "shop-payments"
SERVICES = (ORDERS, PAYMENTS, FRONT)


def minute(m: float) -> datetime:
    return T0 + m * MINUTE


def scores(
    minutes: int,
    lines: dict[int, int] | None = None,
    alerts: dict[tuple[int, str], float] | None = None,
) -> list[Scored]:
    """Every service's score for minutes 0 to `minutes`: 40 lines each unless `lines`
    says otherwise, under the threshold unless `alerts` gives how far over it (score /
    threshold) a service's minute is."""
    rows = []
    for m in range(minutes):
        for service in SERVICES:
            over = (alerts or {}).get((m, service), 0.5)
            rows.append(
                Scored(minute(m), service, over * 2.0, 2.0, over >= 1, (lines or {}).get(m, 40), 2)
            )
    return rows


def fault(fault_id: int, scenario: str, start_m: float | None, end_m: float | None) -> Fault:
    return Fault(
        fault_id,
        scenario,
        "orders-db",
        "ended",
        None if start_m is None else minute(start_m),
        None if end_m is None else minute(end_m),
    )


CAMPAIGN = Campaign(4, 42, "ended", T0, minute(60))


# ---------------------------------------------------------------- choosing


def test_cases_are_chosen_by_rule() -> None:
    faults = [
        fault(1, "db_outage", 10, 11),  # its span runs to 10:13
        fault(2, "error_spike", 20, 22),  # no window alerted: not chosen
        fault(3, "error_spike", 40, 42),
        fault(4, "payments_crash", None, None),  # never injected
    ]
    rows = scores(
        60,
        lines={5: 6, 13: 1, 55: 300},  # 10:13 is the quietest, but in fault 1's margin
        alerts={
            (10, ORDERS): 50.0,
            (11, FRONT): 80.0,  # fault 1's strongest minute
            (30, FRONT): 1.5,
            (50, FRONT): 2.5,  # the worst false alarm
            (40, ORDERS): 3.0,
            (41, FRONT): 9.0,  # fault 3's strongest minute
        },
    )

    chosen = choose(CAMPAIGN, faults, rows, margin_s=120)

    assert [(c.name, c.minute, c.known_wrong) for c in chosen] == [
        ("normal-quiet", minute(5), False),
        ("normal-busy", minute(55), False),
        ("false-alarm", minute(50), True),
        ("db_outage", minute(11), False),
        ("error_spike", minute(41), False),
    ]
    assert [c.fault.id for c in chosen if c.fault is not None] == [1, 3]
    assert chosen[-1].why == "fault 3's minute whose window alerted most"


def test_without_a_false_alarm_or_a_second_normal_minute_those_cases_are_left_out() -> None:
    campaign = Campaign(4, 42, "ended", T0, minute(4))
    rows = scores(4, alerts={(1, ORDERS): 5.0})

    chosen = choose(campaign, [fault(1, "db_outage", 1, 2)], rows, margin_s=60)

    # 10:00 meets no span. Fault 1's runs from 10:01 to 10:03: the minutes 10:01, 10:02
    # and 10:03 (its margin ends as 10:03 starts, which counts) are not normal.
    assert chosen == [
        Choice("normal-quiet", minute(0), "the quietest normal minute"),
        Choice("db_outage", minute(1), "fault 1's minute whose window alerted most",
               fault(1, "db_outage", 1, 2)),
    ]  # fmt: skip


def test_a_case_file_has_its_fields_then_one_line_of_the_shop_per_line() -> None:
    case: dict[str, Any] = {
        "name": "x",
        "verdicts": {"windows": []},
        "lines": [["t", "s", None, "a", {}, None]],
    }

    text = case_json(case)

    assert json.loads(text) == case
    assert text.splitlines()[-3:] == ['    ["t","s",null,"a",{},null]', "  ]", "}"]


# ---------------------------------------------------------------- a real platform-db

TEMPLATES = {"request completed": 1, "database error": 2, "checkout started": 3}
BAD, OTHER = f"{1:032x}", f"{2:032x}"


def stored(when: datetime, service: str, message: str, **fields: Any) -> LogEvent:
    """A line as log-ingestor stores it: OTLP made every number a float (ADR 0024)."""
    nanos = (when - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1) * 1000
    severity = fields.pop("severity", "info")
    trace_id = fields.pop("trace", None)
    attributes = {k: float(v) if isinstance(v, int) else v for k, v in fields.items()}
    content = json.dumps([service, nanos, message, attributes], sort_keys=True)
    return LogEvent(
        event_id=hashlib.sha256(content.encode()).hexdigest()[:32],
        time_unix_nano=nanos,
        service=service,
        severity=severity,
        message=message,
        attributes=attributes,
        trace_id=trace_id,
        span_id=None,
        stream="stdout",
    )


LINES = [
    stored(minute(4.5), FRONT, "checkout started", trace=OTHER),  # not in 10:05's traces
    stored(minute(5) - 100 * S / 1000, FRONT, "checkout started", trace=BAD),  # 10:04:59.9
    stored(minute(5.5), ORDERS, "database error", severity="error", trace=BAD),
    stored(minute(5.5) + S, ORDERS, "request completed", severity="error", method="POST",
           route="/orders", status_code=503, duration_ms=12, request_id="r-1", trace=BAD),
    stored(minute(5.9), PAYMENTS, "request completed", method="GET", route="/healthz",
           status_code=200, duration_ms=1),
    stored(minute(6) + 10 * S, FRONT, "request completed", severity="error", method="POST",
           route="/checkout", status_code=502, duration_ms=20, trace=BAD),
    stored(minute(6.5), FRONT, "request completed", method="GET", route="/products",
           status_code=200, duration_ms=3),  # 10:06, in no trace of 10:05: left out
]  # fmt: skip


def _execute(url: str, sql: str, *params: Any) -> tuple[Any, ...] | None:
    with psycopg.connect(conninfo(url), autocommit=True) as connection:
        cursor = connection.execute(sql.encode(), params or None)
        return cursor.fetchone() if cursor.description else None


@pytest.fixture(scope="module")
def platform_db(docker: None) -> Iterator[tuple[str, int]]:
    """A 20-minute campaign with one db_outage (10:05 to 10:06): the detector scored every
    minute, orders alerted at 10:05 and the storefront at 10:12 (a false alarm), and one
    request of 10:05 alerted as a trace."""
    with database_container() as database:
        url = database.url
        migrate_chaos(url)
        migrate_detector(url)
        store = Store(url)
        try:
            store.save_batch(
                [(event, TEMPLATES[event.message]) for event in LINES],
                {number: text for text, number in TEMPLATES.items()},
                None,
            )
        finally:
            store.close()
        row = _execute(
            url,
            "INSERT INTO chaos.campaigns (seed, scenarios, gap_min_s, gap_max_s, plan,"
            " started_at, planned_end, ended_at, status) VALUES (42, '[]', 1, 2, '{}', %s, %s,"
            " %s, 'ended') RETURNING id",
            T0,
            minute(20),
            minute(20),
        )
        assert row is not None
        campaign = int(row[0])
        _execute(
            url,
            "INSERT INTO chaos.faults (scenario, target, params, duration_s, requested_at,"
            " started_at, ended_at, status, campaign_id) VALUES ('db_outage', 'orders-db',"
            " '{}', 60, %s, %s, %s, 'ended', %s)",
            minute(5),
            minute(5),
            minute(6),
            campaign,
        )
        with psycopg.connect(conninfo(url)) as connection, connection.cursor() as cursor:
            cursor.executemany(
                b"INSERT INTO detector.window_scores (start_at, service, end_at, score,"
                b" threshold, alert, lines, errors, model_version, scored_at)"
                b" VALUES (%s, %s, %s, %s, 2.0, %s, %s, 0, 2, %s)",
                [
                    (r.start, r.service, r.start + MINUTE, r.score, r.alert, r.lines, r.start)
                    for r in scores(
                        20,
                        lines={2: 3, 15: 90},
                        alerts={(5, ORDERS): 10.0, (12, FRONT): 1.3},
                    )
                ],
            )
            cursor.execute(
                b"INSERT INTO detector.anomalies (anomaly_id, kind, detected_at, start_at,"
                b" end_at, services, trace_id, lines, errors, unseen, model, model_version)"
                b" VALUES ('a1', 'trace', %s, %s, %s, %s, %s, 4, 3, '[]', 'shop_traces', 1)",
                (minute(6.5), LINES[1].time, LINES[5].time, [FRONT, ORDERS], BAD),
            )
        yield url, campaign


def test_a_campaign_is_recorded_one_case_a_file(
    platform_db: tuple[str, int], tmp_path: Path
) -> None:
    url, campaign = platform_db

    written = record_campaign(url, tmp_path, campaign=campaign)

    assert [p.relative_to(tmp_path).as_posix() for p in written] == [
        f"campaign-{campaign}/{name}.json"
        for name in ("normal-quiet", "normal-busy", "false-alarm", "db_outage")
    ]
    cases = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in written}
    assert [cases[n]["minute"][11:16] for n in cases] == ["10:02", "10:15", "10:12", "10:05"]
    assert cases["false-alarm"]["known_wrong"] is True
    assert cases["false-alarm"]["verdicts"] == {"windows": [FRONT], "traces": []}


def test_a_case_holds_its_minute_and_the_whole_of_each_trace_in_it(
    platform_db: tuple[str, int], tmp_path: Path
) -> None:
    url, campaign = platform_db
    record_campaign(url, tmp_path, campaign=campaign)

    path = tmp_path / f"campaign-{campaign}" / "db_outage.json"
    case = json.loads(path.read_text(encoding="utf-8"))

    assert case["fault"]["scenario"] == "db_outage"
    assert case["verdicts"] == {"windows": [ORDERS], "traces": [BAD]}
    assert (case["windows_version"], case["traces_version"]) == (2, 1)
    assert case["columns"] == ["time", "service", "severity", "template", "attributes", "trace_id"]
    # The minute's lines, and BAD's lines from just before and after it; not OTHER's.
    times = [datetime.fromisoformat(row[0]).strftime("%H:%M:%S.%f")[:-3] for row in case["lines"]]
    assert [(time, row[1], row[5]) for time, row in zip(times, case["lines"], strict=True)] == [
        ("10:04:59.900", FRONT, BAD),
        ("10:05:30.000", ORDERS, BAD),
        ("10:05:31.000", ORDERS, BAD),
        ("10:05:54.000", PAYMENTS, None),
        ("10:06:10.000", FRONT, BAD),
    ]
    # Only the attributes the detector reads are kept (no request_id), as stored.
    assert case["lines"][2][4] == {
        "method": "POST",
        "route": "/orders",
        "status_code": 503.0,
        "duration_ms": 12.0,
    }


def test_the_command_records_or_says_why_it_cannot(
    platform_db: tuple[str, int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    url, campaign = platform_db
    args = ["record-behaviour", "--database-url", url, "--out", str(tmp_path)]

    assert cli.main([*args, "--campaign", str(campaign)]) == 0
    assert "wrote 4 cases into" in capsys.readouterr().out
    assert cli.main([*args, "--campaign", "999"]) == 1
    assert "nothing recorded: no campaign 999" in capsys.readouterr().out
    assert cli.main([*args, "--margin", "-1"]) == 1
    assert "--margin is a number of seconds" in capsys.readouterr().out
