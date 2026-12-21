"""Discord messages (ADR 0042): what an event's embed says, Discord's limits, no
mentions, and the webhook request itself."""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import timedelta

import httpx
import pytest
from pydantic import SecretStr

from correlator.correlate import Correlator, Event, EventKind, Incident, Severity
from correlator.discord import (
    MAX_EMBEDS,
    MAX_EMBEDS_TOTAL,
    USER_AGENT,
    Notice,
    Webhook,
    embed,
    message,
    size,
)
from correlator_testing import (
    DB_ERROR,
    FAILED,
    MINUTE,
    NOW,
    ORDERS,
    PAYMENTS,
    SF,
    T0,
    S,
    trace,
    window,
)


def an_incident() -> Incident:
    core = Correlator(clock=lambda: NOW)
    core.add(window(ORDERS, minute=1, errors=3, unseen=[(DB_ERROR, 5), (FAILED, 2)]))
    core.add(trace((SF, ORDERS), 75 * S, errors=1, trace_id="ab" * 16))
    core.add(window(PAYMENTS, minute=3, lines=0))
    assert core.open is not None
    return core.open


def notice(
    incident: Incident, kind: EventKind = "opened", severity: Severity = "critical", n: int = 1
) -> Notice:
    return Notice(n, Event(incident.incident_id, kind, severity, NOW), incident)


def fields(one: dict[str, object]) -> dict[str, str]:
    return {field["name"]: field["value"] for field in one["fields"]}  # type: ignore[attr-defined]


def test_an_opened_event_says_what_is_wrong_where_and_since_when() -> None:
    incident = an_incident()

    one = embed(notice(incident))

    assert one["title"] == "Incident opened: critical"
    assert one["color"] == 0xE74C3C  # red
    assert fields(one) == {
        "Services": f"{ORDERS}, {SF}, {PAYMENTS}",
        "Started": f"<t:{int((T0 + MINUTE).timestamp())}:T>",  # each reader's time zone
        "Anomalies": "2 service-minutes, 1 requests",
        "Went silent": PAYMENTS,
        "Error lines in": ORDERS,
        "Log lines never seen in training": f"`{DB_ERROR}` (5 lines)\n`{FAILED}` (2 lines)",
        "Sample requests (trace IDs)": f"`{'ab' * 16}`",
    }
    assert one["footer"] == {"text": f"incident {incident.incident_id}"}
    assert one["timestamp"] == NOW.isoformat()


@pytest.mark.parametrize(
    ("kind", "severity", "title", "color"),
    [
        ("opened", "minor", "Incident opened: minor", 0xF1C40F),
        ("escalated", "major", "Incident escalated: major", 0xE67E22),
        ("resolved", "critical", "Incident resolved", 0x2ECC71),
    ],
)
def test_title_and_colour(kind: EventKind, severity: Severity, title: str, color: int) -> None:
    one = embed(notice(an_incident(), kind, severity))

    assert (one["title"], one["color"]) == (title, color)


def test_a_resolved_event_says_how_long_it_was_unusual() -> None:
    incident = an_incident()  # minute 1 to the end of minute 3

    assert fields(embed(notice(incident, "resolved")))["Unusual for"] == "3 min 0 s"
    assert "Unusual for" not in fields(embed(notice(incident, "opened")))


def test_a_long_or_odd_key_cannot_break_the_embed() -> None:
    incident = an_incident()
    incident.unseen = Counter({"`" * 3 + "x" * 5_000: 1})

    value = fields(embed(notice(incident)))["Log lines never seen in training"]

    assert value.startswith("`'''x")
    assert value.endswith("…` (1 lines)")
    assert value.count("`") == 2  # its own backticks would have ended the code early
    assert len(value) < 250


def test_nobody_is_mentioned_whatever_the_logs_say() -> None:
    incident = an_incident()
    incident.unseen = Counter({"@everyone the database is down": 3})

    body, _ = message([notice(incident)])

    assert body["allowed_mentions"] == {"parse": []}


def test_a_message_holds_up_to_ten_events_and_says_so() -> None:
    incident = an_incident()
    notices = [notice(incident, n=n) for n in range(12)]

    body, count = message(notices)

    assert count == MAX_EMBEDS
    assert len(body["embeds"]) == MAX_EMBEDS
    assert body["content"] == f"Incident opened: critical: {ORDERS}, {SF}, {PAYMENTS} (and 9 more)"


def test_a_message_stays_within_discords_6000_characters() -> None:
    incident = an_incident()
    incident.unseen = Counter({f"{n} {'x' * 190}": 10 + n for n in range(3)})
    incident.sample_traces = [f"{n:032x}" for n in range(5)]
    notices = [notice(incident, n=n) for n in range(10)]

    body, count = message(notices)

    assert 1 <= count < 10
    assert sum(size(one) for one in body["embeds"]) <= MAX_EMBEDS_TOTAL
    assert len(json.dumps(body)) > MAX_EMBEDS_TOTAL / 2  # it did fill the message


def test_every_part_stays_within_discords_limits() -> None:
    incident = an_incident()
    incident.services = [f"service-{n:03d}-{'s' * 60}" for n in range(30)]

    one = embed(notice(incident))

    assert len(one["title"]) <= 256
    assert len(one["fields"]) <= 25
    assert all(len(field["value"]) <= 1_024 for field in one["fields"])
    assert fields(one)["Services"].endswith("…")


def test_the_webhook_posts_and_waits_for_discord_to_save_the_message() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "1"})

    url = "https://discord.com/api/webhooks/123/the-token"
    webhook = Webhook(SecretStr(url), transport=httpx.MockTransport(answer))
    try:
        response = webhook.post({"content": "hello"})
    finally:
        webhook.close()

    assert response.status_code == 200
    [request] = seen
    assert str(request.url) == f"{url}?wait=true"
    assert request.headers["User-Agent"] == USER_AGENT
    assert json.loads(request.content) == {"content": "hello"}


def test_the_http_librarys_own_lines_with_the_url_are_turned_down() -> None:
    Webhook(SecretStr("https://discord.com/api/webhooks/1/t")).close()

    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() == logging.WARNING


@pytest.mark.parametrize(
    ("length", "text"),
    [
        (timedelta(seconds=42), "42 s"),
        (timedelta(minutes=4, seconds=13), "4 min 13 s"),
        (timedelta(hours=2, minutes=5, seconds=9), "2 h 5 min"),
    ],
)
def test_durations_read_like_a_person_wrote_them(length: timedelta, text: str) -> None:
    incident = an_incident()
    incident.last_end = incident.started + length

    assert fields(embed(notice(incident, "resolved")))["Unusual for"] == text
