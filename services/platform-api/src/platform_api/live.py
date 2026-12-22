"""/api/ws/live (ADR 0056): the dashboards' live feed, over a WebSocket.

**The conversation.** Every message is a JSON object with a `type`.

1. The dashboard connects, then signs in with its first message, within
   `LIVE_SIGN_IN_S` (5 s): `{"type": "auth", "token": "<access token>"}`. The token goes
   in a message, not the URL: URLs end up in logs, and a browser cannot send an
   Authorization header with a WebSocket. Answer: `{"type": "ready", "user", "role",
   "expires_at"}`.
2. It says what it wants, and can say it again at any time (each replaces the last):
   `{"type": "subscribe", "channels": {"logs": {"service": [...], "severity": [...],
   "trace_id": ...}, "anomalies": {"service": [...], "kind": [...]}, "incidents": {}}}`.
   A channel left out is not sent; a filter left out or null lets everything through.
   Answer: `{"type": "subscribed", "channels": ...}`.
3. Frames come as they happen (feed.py): `log`, `anomaly`, `judged` (how far the detector
   has judged) and `incident`, each `{"type", "data"}`.

**Its limits.**

- **The token's life.** The socket closes (4401) when the access token expires, unless
  the dashboard sent a newer one first (another `auth` message, the same user).
- **A dashboard that falls behind** has at most `LIVE_QUEUE` frames waiting. Those
  that would not fit are dropped, and it gets `{"type": "missed", "count": n}` where
  they would have been: it can catch up through the REST routes. One slow dashboard
  never holds up the others, nor the feed.
- **At most `LIVE_MAX_CONNECTIONS`** dashboards per process; the next one is closed with
  1013 (try again later).
- A message it cannot read is answered with `{"type": "error", "message"}`; the socket
  stays open.

Close codes: 4401 not signed in, or the token expired or is not the same user's; 1013
too many dashboards. The log names the user, never the token.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from platform_api.auth import Services
from platform_api.config import PREFIX
from platform_api.feed import Item
from platform_api.metrics import DASHBOARDS, MISSED_FRAMES
from platform_api.tokens import InvalidTokenError
from platform_api.users import User
from py_common.logs import get_logger

logger = get_logger()

router = APIRouter(prefix=PREFIX, tags=["live"])

NOT_SIGNED_IN = 4401
TRY_LATER = 1013
CHECK_S = 1.0  # how often a quiet socket checks its token's expiry
MAX_LIST = 20  # values in one filter
TraceId = Annotated[str, Field(pattern="^[0-9a-f]{32}$")]
Name = Annotated[str, Field(min_length=1, max_length=64)]


# ---------------------------------------------------------------- what dashboards send
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LogFilter(_Strict):
    service: Annotated[list[Name], Field(max_length=MAX_LIST)] | None = None
    severity: Annotated[list[Name], Field(max_length=MAX_LIST)] | None = None
    trace_id: TraceId | None = None


class AnomalyFilter(_Strict):
    service: Annotated[list[Name], Field(max_length=MAX_LIST)] | None = None
    kind: list[Literal["window", "trace"]] | None = None


class IncidentFilter(_Strict):
    pass


class Channels(_Strict):
    logs: LogFilter | None = None
    anomalies: AnomalyFilter | None = None
    incidents: IncidentFilter | None = None


class Subscribe(_Strict):
    type: Literal["subscribe"]
    channels: Channels


class Auth(_Strict):
    type: Literal["auth"]
    token: str = Field(min_length=1, max_length=4_096)


_MESSAGE: TypeAdapter[Subscribe | Auth] = TypeAdapter(
    Annotated[Subscribe | Auth, Field(discriminator="type")]
)


def wants(channels: Channels, item: Item) -> bool:
    """Whether a dashboard that asked for `channels` gets the item."""
    if item.channel == "logs":
        logs = channels.logs
        return (
            logs is not None
            and _among(logs.service, item.services)
            and (logs.severity is None or item.severity in logs.severity)
            and (logs.trace_id is None or item.trace_id == logs.trace_id)
        )
    if item.channel == "anomalies":
        anomalies = channels.anomalies
        if anomalies is None:
            return False
        if item.kind is None:  # how far the detector has judged: for every one
            return True
        return _among(anomalies.service, item.services) and (
            anomalies.kind is None or item.kind in anomalies.kind
        )
    return channels.incidents is not None


def _among(wanted: list[str] | None, services: tuple[str, ...]) -> bool:
    return wanted is None or any(service in wanted for service in services)


# ---------------------------------------------------------------- one dashboard
@dataclass(frozen=True)
class Missed:
    count: int


@dataclass(eq=False)
class Subscriber:
    """One dashboard's frames, waiting to be sent."""

    user: User
    expires_at: datetime
    size: int
    channels: Channels = field(default_factory=Channels)  # nothing until it subscribes
    missed: int = 0  # dropped since the last Missed was queued
    queue: asyncio.Queue[str | Missed] = field(init=False)

    def __post_init__(self) -> None:
        self.queue = asyncio.Queue(self.size + 1)  # one more, for a Missed

    def offer(self, item: Item) -> None:
        """Queues the item, or drops it if the dashboard is too far behind. Runs on the
        event loop, as the sender does."""
        if not wants(self.channels, item):
            return
        if self.queue.qsize() >= self.size:
            self.missed += 1
            MISSED_FRAMES.inc()
            return
        if self.missed:  # where the dropped ones were; it takes the one spare place
            self.queue.put_nowait(Missed(self.missed))
            self.missed = 0
        self.queue.put_nowait(item.text)


# ---------------------------------------------------------------- every dashboard
class Hub:
    """The process's dashboards. The feed's thread hands it items; it queues each for
    every dashboard that wants it, on the event loop."""

    def __init__(self, max_connections: int, queue: int) -> None:
        self.max_connections = max_connections
        self.queue = queue
        self.subscribers: set[Subscriber] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def deliver(self, item: Item) -> None:
        """From any thread."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._dispatch, item)

    def _dispatch(self, item: Item) -> None:
        for subscriber in self.subscribers:
            subscriber.offer(item)

    def join(self, user: User, expires_at: datetime) -> Subscriber | None:
        if len(self.subscribers) >= self.max_connections:
            return None
        subscriber = Subscriber(user, expires_at, self.queue)
        self.subscribers.add(subscriber)
        DASHBOARDS.inc()
        return subscriber

    def leave(self, subscriber: Subscriber) -> None:
        if subscriber in self.subscribers:
            self.subscribers.remove(subscriber)
            DASHBOARDS.dec()


# ---------------------------------------------------------------- the route
class _Closing(Exception):  # noqa: N818 (an outcome, not an error)
    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


@router.websocket("/ws/live")
async def live(websocket: WebSocket) -> None:
    needs: Services = websocket.app.state.services
    hub: Hub = websocket.app.state.hub
    await websocket.accept()
    subscriber: Subscriber | None = None
    try:
        user, expires_at = await _sign_in(websocket, needs)
        subscriber = hub.join(user, expires_at)
        if subscriber is None:
            raise _Closing(TRY_LATER, "too many dashboards: try again later")
        logger.info("live connected", user=user.username, role=user.role)
        await _ready(websocket, subscriber)
        await _serve(websocket, subscriber, needs)
    except _Closing as closing:
        if subscriber is not None:
            logger.info("live closed", user=subscriber.user.username, reason=closing.reason)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):  # it may have gone
            await websocket.close(closing.code, closing.reason)
    except WebSocketDisconnect:
        pass
    finally:
        if subscriber is not None:
            hub.leave(subscriber)
            logger.info("live disconnected", user=subscriber.user.username)


async def _sign_in(websocket: WebSocket, needs: Services) -> tuple[User, datetime]:
    try:
        text = await asyncio.wait_for(websocket.receive_text(), needs.settings.live_sign_in_s)
    except TimeoutError:
        raise _Closing(NOT_SIGNED_IN, "sign in first: send {type: auth, token}") from None
    message = _read(text)
    if not isinstance(message, Auth):
        raise _Closing(NOT_SIGNED_IN, "sign in first: send {type: auth, token}")
    return _token(message, needs)


def _token(message: Auth, needs: Services) -> tuple[User, datetime]:
    try:
        user, expires_at = needs.tokens.read_access_until(message.token)
    except InvalidTokenError:
        raise _Closing(NOT_SIGNED_IN, "access token not valid or expired") from None
    return user, expires_at


def _read(text: str) -> Subscribe | Auth | str:
    """The message, or why it cannot be read."""
    try:
        return _MESSAGE.validate_json(text)
    except ValidationError as exc:
        error = exc.errors(include_url=False, include_input=False)[0]
        where = ".".join(str(part) for part in error["loc"])
        return f"{where}: {error['msg']}" if where else error["msg"]


async def _ready(websocket: WebSocket, subscriber: Subscriber) -> None:
    await websocket.send_text(
        json.dumps(
            {
                "type": "ready",
                "user": subscriber.user.username,
                "role": subscriber.user.role,
                "expires_at": subscriber.expires_at.isoformat().replace("+00:00", "Z"),
            }
        )
    )


async def _serve(websocket: WebSocket, subscriber: Subscriber, needs: Services) -> None:
    """Sends and receives until the dashboard leaves or the socket must close.

    Neither task outlives it, even when it is cancelled (the server stopping, or a test
    client leaving), and how each ended is always read. If both ended at once, a
    _Closing is raised first, as it says how to close; then a bug; then the dashboard
    leaving.

    It waits with asyncio.wait, never gather: a gather cancelled while it waits raises a
    CancelledError of its own making, which the server's cancel scope (anyio) does not
    take for its own, so the cancellation would escape it."""
    tasks = [
        asyncio.create_task(_send(websocket, subscriber, needs.now)),
        asyncio.create_task(_receive(websocket, subscriber, needs)),
    ]
    for task in tasks:
        task.add_done_callback(_mark_read)
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)  # the cancelled one ends at its next step
    ended = [task.exception() for task in tasks if not task.cancelled()]
    problems = sorted((end for end in ended if isinstance(end, Exception)), key=_first)
    if problems:
        raise problems[0]


def _mark_read(task: asyncio.Task[None]) -> None:
    """Marks how the task ended as read, even if nothing waits for it any more."""
    if not task.cancelled():
        task.exception()


def _first(problem: Exception) -> int:
    if isinstance(problem, _Closing):
        return 0
    return 2 if isinstance(problem, WebSocketDisconnect) else 1


async def _send(websocket: WebSocket, subscriber: Subscriber, now: Callable[[], datetime]) -> None:
    while True:
        left = (subscriber.expires_at - now()).total_seconds()
        if left <= 0:
            raise _Closing(NOT_SIGNED_IN, "access token expired: sign in again")
        if subscriber.missed and subscriber.queue.empty():
            await websocket.send_text(json.dumps({"type": "missed", "count": subscriber.missed}))
            subscriber.missed = 0
        try:
            frame = await asyncio.wait_for(subscriber.queue.get(), min(left, CHECK_S))
        except TimeoutError:
            continue
        if isinstance(frame, Missed):
            await websocket.send_text(json.dumps({"type": "missed", "count": frame.count}))
        else:
            await websocket.send_text(frame)


async def _receive(websocket: WebSocket, subscriber: Subscriber, needs: Services) -> None:
    while True:
        message = _read(await websocket.receive_text())
        if isinstance(message, str):
            await websocket.send_text(json.dumps({"type": "error", "message": message}))
        elif isinstance(message, Auth):
            user, expires_at = _token(message, needs)
            if user.user_id != subscriber.user.user_id:
                raise _Closing(NOT_SIGNED_IN, "a token of another user")
            subscriber.expires_at = expires_at
            await _ready(websocket, subscriber)
        else:
            subscriber.channels = message.channels
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "subscribed",
                        "channels": message.channels.model_dump(exclude_none=True),
                    }
                )
            )
