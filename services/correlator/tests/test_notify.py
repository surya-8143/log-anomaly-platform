"""The Discord notifier (ADR 0042): the outbox oldest first, one message every few
seconds at most, Discord's rate limits, failures and refusals, events too old to send,
and a webhook URL that never reaches the logs. Discord is httpx's MockTransport here;
test_service.py posts to a fake webhook over real HTTP."""

from __future__ import annotations

import io
import itertools
import json
import logging
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

import httpx
import pytest
from prometheus_client import REGISTRY
from pydantic import SecretStr

from correlator.config import SERVICE
from correlator.correlate import Correlator, Event, Incident
from correlator.discord import Notice, Outcome, Webhook
from correlator.notify import Notifier
from correlator_testing import NOW, TOKEN, WEBHOOK_PATH, window
from py_common.logs import configure_logging

URL = f"https://discord.com{WEBHOOK_PATH}"
Answer = httpx.Response | Callable[[httpx.Request], httpx.Response]


def an_incident() -> Incident:
    core = Correlator(clock=lambda: NOW)
    core.add(window())
    assert core.open is not None
    return core.open


def notice(event_id: int, at: datetime = NOW) -> Notice:
    incident = an_incident()
    return Notice(event_id, Event(incident.incident_id, "opened", "minor", at), incident)


def unreachable(request: httpx.Request) -> httpx.Response:
    # httpx's own errors can hold the URL in their text: this one does on purpose.
    raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)


class MemoryOutbox:
    """The events table, in memory."""

    def __init__(self, notices: Sequence[Notice]) -> None:
        self.notices = {notice.event_id: notice for notice in notices}
        self.outcomes: dict[int, Outcome] = {}
        self.asked = 0
        self.elapsed = timedelta()  # the fake clock: NOW + elapsed

    def add(self, *notices: Notice) -> None:
        self.notices.update((notice.event_id, notice) for notice in notices)

    def unsent(self, limit: int) -> list[Notice]:
        self.asked += 1
        waiting = [n for i, n in sorted(self.notices.items()) if i not in self.outcomes]
        return waiting[:limit]

    def mark_notified(self, event_ids: Sequence[int], outcome: Outcome, at: datetime) -> None:
        assert at == NOW + self.elapsed
        for event_id in event_ids:
            assert event_id not in self.outcomes, "marked twice"
            self.outcomes[event_id] = outcome


class Run:
    """A notifier with a fake clock, an outbox in memory and a scripted Discord: each
    request gets the next answer, then 200."""

    def __init__(self, *answers: Answer, events: int = 3, max_age_s: float = 3_600) -> None:
        self.outbox = MemoryOutbox([notice(n) for n in range(1, events + 1)])
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []
        self.webhook = Webhook(SecretStr(URL), transport=httpx.MockTransport(self._answer))
        self.notifier = Notifier(
            self.outbox,
            self.webhook,
            every=timedelta(seconds=5),
            max_age=timedelta(seconds=max_age_s),
            clock=lambda: NOW + self.outbox.elapsed,
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else httpx.Response(200, json={"id": "1"})
        return answer(request) if callable(answer) else answer

    def at(self, seconds: float) -> int:
        """Calls the notifier `seconds` after the start: how many events the message it
        posted held, 0 if it posted none."""
        self.outbox.elapsed = timedelta(seconds=seconds)
        before = len(self.requests)
        self.notifier()
        if len(self.requests) == before:
            return 0
        [request] = self.requests[before:]
        return len(json.loads(request.content)["embeds"])

    def sent(self) -> list[int]:
        return sorted(i for i, outcome in self.outbox.outcomes.items() if outcome == "sent")


def counted(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_it_sends_the_outbox_oldest_first_and_marks_what_discord_took() -> None:
    run = Run(events=3)

    assert run.at(0) == 3  # one message, three events

    assert run.sent() == [1, 2, 3]
    [request] = run.requests
    assert [e["title"] for e in json.loads(request.content)["embeds"]] == [
        "Incident opened: minor"
    ] * 3


def test_a_message_holds_ten_events_and_the_rest_wait_their_turn() -> None:
    run = Run(events=12)

    assert run.at(0) == 10
    assert run.at(4.9) == 0  # one message every 5 s at most
    assert run.at(5) == 2

    assert run.sent() == list(range(1, 13))


def test_once_the_outbox_is_empty_it_looks_again_only_when_woken() -> None:
    run = Run(events=1)
    run.at(0)
    run.at(10)  # finds nothing: stops looking
    asked = run.outbox.asked

    run.at(20)
    run.at(30)
    assert run.outbox.asked == asked

    run.outbox.add(notice(2))
    run.notifier.wake()
    assert run.at(40) == 1
    assert run.sent() == [1, 2]


def test_a_429_waits_as_long_as_discord_says() -> None:
    limited = httpx.Response(429, json={"message": "You are being rate limited.",
                                        "retry_after": 12.5, "global": False})  # fmt: skip
    run = Run(limited)
    before = counted("correlator_discord_requests_total", result="rate_limited")

    assert run.at(0) == 3  # posted, refused for now
    assert run.sent() == []
    assert run.at(12.4) == 0
    assert run.at(12.5) == 3

    assert run.sent() == [1, 2, 3]
    assert counted("correlator_discord_requests_total", result="rate_limited") - before == 1


def test_a_429_without_a_body_waits_for_its_retry_after_header() -> None:
    run = Run(httpx.Response(429, headers={"Retry-After": "7"}))

    run.at(0)

    assert run.at(6.9) == 0
    assert run.at(7) == 3


def test_a_used_up_rate_limit_waits_for_its_reset() -> None:
    last = httpx.Response(
        200,
        json={"id": "1"},
        headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "30.5"},
    )
    run = Run(last, events=12)

    run.at(0)

    assert run.at(5) == 0  # its own 5 s are over, Discord's 30.5 s are not
    assert run.at(30.5) == 2


def test_unreachable_or_failing_discord_is_tried_again_later_and_later() -> None:
    run = Run(unreachable, httpx.Response(500), httpx.Response(503), unreachable, events=1)
    tries = []
    for second in range(40):
        if run.at(second):
            tries.append(second)

    assert tries == [0, 2, 6, 14, 30]  # waits 2, 4, 8, 16 s, then Discord answers
    assert run.sent() == [1]


def test_after_many_failures_it_waits_five_minutes_at_most() -> None:
    run = Run(*[unreachable] * 20, events=1)
    tries = [second for second in range(0, 3_000, 1) if run.at(second)]

    gaps = [later - earlier for earlier, later in itertools.pairwise(tries)]
    assert max(gaps) == 300


def test_a_refused_webhook_stops_the_notifier_and_leaves_the_events() -> None:
    run = Run(httpx.Response(404, json={"message": "Unknown Webhook", "code": 10015}))

    run.at(0)
    run.notifier.wake()
    for second in (10, 600, 3_000):
        assert run.at(second) == 0

    assert run.notifier.stopped
    assert len(run.requests) == 1  # Discord asks not to use it again
    assert run.outbox.outcomes == {}  # still in the outbox for a fixed URL
    assert counted("correlator_notifier_stopped") == 1


def test_a_message_discord_rejects_is_marked_and_the_rest_go_on() -> None:
    bad = httpx.Response(400, json={"message": "Invalid Form Body", "code": 50035})
    run = Run(bad, events=12)

    assert run.at(0) == 10
    assert run.at(0.5) == 2

    assert set(run.outbox.outcomes.values()) == {"rejected", "sent"}
    assert sorted(i for i, o in run.outbox.outcomes.items() if o == "rejected") == list(
        range(1, 11)
    )


def test_events_too_old_to_matter_are_expired_not_sent() -> None:
    run = Run(events=0, max_age_s=3_600)
    run.outbox.add(notice(1, at=NOW - timedelta(hours=2)), notice(2, at=NOW))

    assert run.at(0) == 0  # marks the old one, sends nothing
    assert run.at(0.5) == 1

    assert run.outbox.outcomes == {1: "expired", 2: "sent"}


def test_the_webhook_url_never_reaches_the_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("httpx", "httpcore"):  # as if nothing had turned them down yet
        monkeypatch.setattr(logging.getLogger(name), "level", logging.NOTSET)
    out = io.StringIO()
    configure_logging(SERVICE, "debug", stream=out)
    try:
        run = Run(
            unreachable,
            httpx.Response(500, text=f"upstream {URL} failed"),
            httpx.Response(429, json={"retry_after": 1}),
            httpx.Response(400, json={"message": "Invalid Form Body", "code": 50035}),
            httpx.Response(200, json={"id": "1"}),
            httpx.Response(404, json={"message": "Unknown Webhook", "code": 10015}),
            events=40,
        )
        for second in range(0, 120):
            run.at(second)
    finally:
        configure_logging(SERVICE)

    logged = out.getvalue()
    assert len(run.requests) == 6
    assert "discord message sent" in logged
    assert "notifications stopped" in logged
    assert TOKEN not in logged
    assert "/api/webhooks" not in logged
