"""Discord messages for incident events, and the webhook they are posted to (ADR 0042).

A webhook needs no bot and no login: its URL holds the token, so **the URL is the
secret**. It is never logged, and neither is any error text that could hold it. httpx
and httpcore name the URL in their own log lines, so they are turned down to warnings
here.

Each event becomes one embed (a card with a coloured edge). One message holds up to 10,
so a burst of events goes out as a few messages. Discord's limits, checked on 2026-12-21
(docs.discord.com, "Execute Webhook" and "Embed Limits"):

- content up to 2,000 characters; up to 10 embeds in a message;
- an embed's title up to 256 characters, up to 25 fields, a field's value up to 1,024,
  a footer up to 2,048; a message's embeds together up to 6,000 characters.

Messages mention nobody (``allowed_mentions``): a log line's text, which ends up in the
unseen keys, could otherwise ping the whole server with "@everyone".
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
from pydantic import SecretStr

from correlator.correlate import Event, Incident

#: How the notifier handled an event: Discord took it, it was too old to send, or
#: Discord refused the message it was in.
Outcome = Literal["sent", "expired", "rejected"]

MAX_EMBEDS = 10
MAX_EMBEDS_TOTAL = 6_000
MAX_CONTENT = 2_000
MAX_TITLE = 256
MAX_FIELD = 1_024
UNSEEN_SHOWN = 3
TRACES_SHOWN = 3
KEY_SHOWN = 200  # characters of an unseen key

COLORS = {"minor": 0xF1C40F, "major": 0xE67E22, "critical": 0xE74C3C}  # yellow to red
RESOLVED_COLOR = 0x2ECC71  # green

# Discord asks HTTP clients for "DiscordBot ($url, $versionNumber)": the client library's
# URL and version. That library is httpx.
USER_AGENT = f"DiscordBot (https://github.com/encode/httpx, {httpx.__version__})"


@dataclass(frozen=True)
class Notice:
    """An event waiting in the outbox, with its incident as it is now."""

    event_id: int
    event: Event
    incident: Incident


def title(event: Event) -> str:
    if event.kind == "resolved":
        return "Incident resolved"
    return f"Incident {event.kind}: {event.severity}"


def embed(notice: Notice) -> dict[str, Any]:
    """One event as a Discord embed. Times are Discord timestamps (``<t:…:T>``), which
    each reader sees in their own time zone."""
    event, incident = notice.event, notice.incident
    fields = [
        _field("Services", ", ".join(incident.services), inline=True),
        _field("Started", _stamp(incident.started), inline=True),
    ]
    if event.kind == "resolved":
        fields.append(
            _field("Unusual for", _duration(incident.last_end - incident.started), inline=True)
        )
    fields.append(
        _field(
            "Anomalies",
            f"{incident.windows} service-minutes, {incident.traces} requests",
            inline=True,
        )
    )
    if incident.silent_services:
        fields.append(_field("Went silent", ", ".join(incident.silent_services)))
    if incident.error_services:
        fields.append(_field("Error lines in", ", ".join(incident.error_services)))
    if unseen := incident.top_unseen(UNSEEN_SHOWN):
        lines = [f"`{_clean(key)}` ({count} lines)" for key, count in unseen]
        fields.append(_field("Log lines never seen in training", "\n".join(lines)))
    if incident.sample_traces:
        traces = [f"`{trace_id}`" for trace_id in incident.sample_traces[:TRACES_SHOWN]]
        fields.append(_field("Sample requests (trace IDs)", "\n".join(traces)))
    color = RESOLVED_COLOR if event.kind == "resolved" else COLORS[event.severity]
    return {
        "title": _clip(title(event), MAX_TITLE),
        "color": color,
        "fields": fields,
        "footer": {"text": f"incident {incident.incident_id}"},
        "timestamp": event.at.isoformat(),
    }


def size(one: dict[str, Any]) -> int:
    """An embed's characters, as Discord counts them towards a message's 6,000."""
    fields = sum(len(field["name"]) + len(field["value"]) for field in one["fields"])
    return len(one["title"]) + len(one.get("description", "")) + fields + len(one["footer"]["text"])


def message(notices: Sequence[Notice]) -> tuple[dict[str, Any], int]:
    """A message with as many of the notices as fit, from the first (always at least
    one): its JSON body, and how many notices it holds."""
    embeds = [embed(notices[0])]
    total = size(embeds[0])
    for notice in notices[1:MAX_EMBEDS]:
        candidate = embed(notice)
        if total + size(candidate) > MAX_EMBEDS_TOTAL:
            break
        embeds.append(candidate)
        total += size(candidate)
    held = notices[: len(embeds)]
    # The text line is what phones show in a notification.
    first = held[0]
    content = f"{title(first.event)}: {', '.join(first.incident.services)}"
    if len(held) > 1:
        content += f" (and {len(held) - 1} more)"
    body = {
        "content": _clip(content, MAX_CONTENT),
        "embeds": embeds,
        "allowed_mentions": {"parse": []},
    }
    return body, len(held)


class Webhook:
    """One Discord webhook."""

    def __init__(
        self,
        url: SecretStr,
        *,
        timeout_s: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        for name in ("httpx", "httpcore"):  # their lines name the URL, which is the secret
            logging.getLogger(name).setLevel(logging.WARNING)
        self._url = url
        self._http = httpx.Client(
            timeout=timeout_s,
            transport=transport,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=False,
        )

    def post(self, body: dict[str, Any]) -> httpx.Response:
        """Posts a message. `wait=true`: Discord answers once the message is saved, so
        a success means it is in the channel (without it, a message that is not saved
        gives no error). Raises httpx.HTTPError when Discord cannot be reached."""
        return self._http.post(self._url.get_secret_value(), params={"wait": "true"}, json=body)

    def close(self) -> None:
        self._http.close()


def _field(name: str, value: str, *, inline: bool = False) -> dict[str, Any]:
    return {"name": name, "value": _clip(value, MAX_FIELD), "inline": inline}


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _clean(key: str) -> str:
    """A key inside `code`: a backtick of its own would end the code early."""
    return _clip(key.replace("`", "'"), KEY_SHOWN)


def _stamp(at: datetime) -> str:
    return f"<t:{int(at.timestamp())}:T>"


def _duration(length: timedelta) -> str:
    seconds = max(int(length.total_seconds()), 0)
    hours, rest = divmod(seconds, 3_600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {seconds} s"
    return f"{seconds} s"
