"""The Discord notifier (ADR 0042): incident events from the outbox to a webhook.

It is a chore of the correlator's loop, called after every poll. One call sends at most
one message and never sleeps: when it may not send yet, it returns, and a later call
sends. So the loop waits for Discord only during a request (`NOTIFY_TIMEOUT_S` at most).

- **Oldest first,** up to 10 events in one message, and at most one message every
  `NOTIFY_EVERY_S` (5 s): a burst of events goes out as a few messages, not a flood.
- **Discord's own limits:** a message that used up the webhook's allowance waits for
  `X-RateLimit-Reset-After`; a 429 waits for its `retry_after`.
- **Discord unreachable or failing (5xx):** the same message again after 2 s, 4 s, 8 s…
  up to 5 minutes. Events wait in the outbox meanwhile; none is lost.
- **The webhook refused (401, 403, 404):** it was deleted or the URL is wrong. Discord
  asks clients not to use it again, and too many refused requests get the IP banned for
  a while, so the notifier stops until the correlator restarts. Correlation goes on.
- **A message refused (other 4xx):** its events are marked `rejected` (a bug to fix, not
  something a retry mends).
- **Too old:** events older than `NOTIFY_MAX_AGE_S` (an hour) are marked `expired`.
- **At least once:** events are marked after Discord confirms. A crash in between sends
  them again at the next start.

Logs never hold the URL: errors are logged by their type only (ConnectError,
ReadTimeout), never by their text.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx

from correlator import metrics
from correlator.correlate import Clock, wall_clock
from correlator.discord import MAX_EMBEDS, Notice, Outcome, message
from py_common.logs import get_logger

logger = get_logger()

BACKOFF_FIRST = timedelta(seconds=2)
BACKOFF_MAX = timedelta(minutes=5)
# Discord says how long to wait after a 429; a value beyond this is taken as this.
RETRY_AFTER_MAX = timedelta(hours=1)
RETRY_AFTER_UNKNOWN = timedelta(seconds=5)


class Outbox(Protocol):
    """The part of the store the notifier uses (store.py)."""

    def unsent(self, limit: int) -> list[Notice]: ...
    def mark_notified(self, event_ids: Sequence[int], outcome: Outcome, at: datetime) -> None: ...


class Poster(Protocol):
    """The part of the webhook the notifier uses (discord.py)."""

    def post(self, body: dict[str, Any]) -> httpx.Response: ...


class Notifier:
    """Sends the outbox's events to Discord, one message per call at most."""

    def __init__(
        self,
        outbox: Outbox,
        webhook: Poster,
        *,
        every: timedelta,
        max_age: timedelta,
        clock: Clock = wall_clock,
    ) -> None:
        self._outbox = outbox
        self._webhook = webhook
        self._every = every
        self._max_age = max_age
        self._clock = clock
        self._pending = True  # look for events a previous run left unsent
        self._not_before: datetime | None = None
        self._failures = 0  # in a row
        self.stopped = False

    def wake(self) -> None:
        """New events are in the outbox."""
        self._pending = True

    def __call__(self) -> None:
        if self.stopped or not self._pending:
            return
        now = self._clock()
        if self._not_before is not None and now < self._not_before:
            return
        notices = self._outbox.unsent(MAX_EMBEDS)
        if not notices:
            self._pending = False
            return
        old = [notice for notice in notices if now - notice.event.at > self._max_age]
        if old:  # the oldest come first; the next call goes on with the rest
            self._mark(old, "expired", now)
            logger.warning("notifications expired", events=len(old))
            return
        body, count = message(notices)
        held = notices[:count]
        try:
            response = self._webhook.post(body)
        except httpx.HTTPError as exc:  # its text could hold the URL: only its type
            self._retry_later(now, "failed", type(exc).__name__)
            return
        self._answered(now, response, held)

    def _answered(self, now: datetime, response: httpx.Response, held: list[Notice]) -> None:
        status = response.status_code
        if response.is_success:
            self._mark(held, "sent", now)
            metrics.DISCORD_REQUESTS.labels(result="sent").inc()
            self._failures = 0
            self._not_before = now + self._every
            if response.headers.get("X-RateLimit-Remaining") == "0":
                reset = _seconds(response.headers.get("X-RateLimit-Reset-After"))
                if reset is not None:
                    self._not_before = max(self._not_before, now + reset)
            logger.info(
                "discord message sent",
                events=len(held),
                incidents=sorted({notice.incident.incident_id for notice in held}),
            )
        elif status == 429:
            metrics.DISCORD_REQUESTS.labels(result="rate_limited").inc()
            wait = _retry_after(response)
            self._not_before = now + wait
            logger.warning(
                "discord rate limit: waiting",
                retry_after_s=wait.total_seconds(),
                scope=response.headers.get("X-RateLimit-Scope"),
            )
        elif status in (401, 403, 404):
            metrics.DISCORD_REQUESTS.labels(result="refused").inc()
            metrics.NOTIFIER_STOPPED.set(1)
            self.stopped = True
            logger.error(
                "discord webhook refused: notifications stopped until a restart",
                status=status,
                detail="deleted, or DISCORD_WEBHOOK_URL is wrong",
            )
        elif 400 <= status < 500:
            metrics.DISCORD_REQUESTS.labels(result="rejected").inc()
            self._mark(held, "rejected", now)
            code, text = _error(response)
            logger.error("discord refused a message", status=status, code=code, detail=text)
        else:
            self._retry_later(now, "failed", f"HTTP {status}")

    def _retry_later(self, now: datetime, result: str, err: str) -> None:
        metrics.DISCORD_REQUESTS.labels(result=result).inc()
        self._failures += 1
        wait = min(BACKOFF_FIRST * 2 ** (self._failures - 1), BACKOFF_MAX)
        self._not_before = now + wait
        logger.warning("discord not reached: will retry", err=err, retry_in_s=wait.total_seconds())

    def _mark(self, notices: list[Notice], outcome: Outcome, now: datetime) -> None:
        self._outbox.mark_notified([notice.event_id for notice in notices], outcome, now)
        metrics.NOTIFICATIONS.labels(outcome=outcome).inc(len(notices))


def _seconds(value: object) -> timedelta | None:
    """A number of seconds from a header or a JSON body; None if it is not one."""
    try:
        seconds = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return timedelta(seconds=seconds)


def _retry_after(response: httpx.Response) -> timedelta:
    """How long a 429 says to wait: its body's `retry_after`, else its Retry-After
    header, else a few seconds."""
    try:
        body = response.json()
    except ValueError:
        body = None
    wait = _seconds(body.get("retry_after")) if isinstance(body, dict) else None
    if wait is None:
        wait = _seconds(response.headers.get("Retry-After"))
    return min(wait if wait is not None else RETRY_AFTER_UNKNOWN, RETRY_AFTER_MAX)


def _error(response: httpx.Response) -> tuple[object, object]:
    """Discord's error code and message from a refused request's body, if it has them."""
    try:
        body = response.json()
    except ValueError:
        return None, None
    if not isinstance(body, dict):
        return None, None
    return body.get("code"), body.get("message")
